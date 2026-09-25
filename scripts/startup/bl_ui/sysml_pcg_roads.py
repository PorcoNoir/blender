# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Procedural road networks from OpenDRIVE (.xodr).

Reads an OpenDRIVE 1.4+ description and builds one mesh object per road:

* plan view geometry: ``line``, ``arc``, ``spiral`` (Euler, integrated
  numerically), ``poly3`` and ``paramPoly3`` (arcLength or normalized);
* ``elevationProfile`` (z along s) and ``laneOffset`` (lateral shift of the
  lane-0 border);
* ``laneSection``s with left / right lanes and cubic ``width`` records —
  each lane becomes a quad strip with a material by lane type (asphalt,
  sidewalk, shoulder, median);
* ``roadMark``s at lane borders (solid / broken, white / yellow) as thin
  raised strips;
* ``junction``s: connecting roads are built like any other road and grouped.

Every road object stores its sampled reference line (``pcg_refline``, metres)
and lateral lane extents, so `sysml_pcg_crg.export_crg` can write an OpenCRG
surface that follows the road. Road meshes are also valid `surface` targets
for PCG scatter (street furniture, trees along a road).

Network *generators* write valid OpenDRIVE for typical cases so "various"
networks can be produced procedurally: `write_xodr(kind, path, ...)` with
kind = ``straight`` | ``curvy`` | ``crossroads`` | ``grid`` | ``ring``.

API: `build_network(xodr_path, name)`, `parse_xodr(path)`, `write_xodr(...)`;
operators `object.pcg_roads`, `object.pcg_roads_example`; MCP `blender_pcg_roads`.
Lengths in the file are metres; meshes are converted to scene units.
"""

import json
import math
import os
import xml.etree.ElementTree as ET

try:
    import bpy
    from mathutils import Vector
    from bl_ui.sysml_units import to_blender_length
except ImportError:      # parser / writer usable from plain Python (tests, tooling)
    bpy = None
    Vector = tuple
    to_blender_length = None

PCG_KEY = "sysml_pcg"
ROADS_PREFIX = "PCG "
LANE_MATERIALS = {
    "driving": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "entry": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "exit": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "onRamp": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "offRamp": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "connectingRamp": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "stop": ("PCG Asphalt", (0.045, 0.045, 0.05, 1.0)),
    "parking": ("PCG Shoulder", (0.25, 0.25, 0.26, 1.0)),
    "shoulder": ("PCG Shoulder", (0.25, 0.25, 0.26, 1.0)),
    "border": ("PCG Shoulder", (0.25, 0.25, 0.26, 1.0)),
    "restricted": ("PCG Shoulder", (0.25, 0.25, 0.26, 1.0)),
    "sidewalk": ("PCG Sidewalk", (0.55, 0.53, 0.50, 1.0)),
    "walking": ("PCG Sidewalk", (0.55, 0.53, 0.50, 1.0)),
    "biking": ("PCG Bike Lane", (0.35, 0.15, 0.12, 1.0)),
    "median": ("PCG Median", (0.20, 0.32, 0.12, 1.0)),
    "none": ("PCG Median", (0.20, 0.32, 0.12, 1.0)),
}
MARK_MATERIALS = {
    "white": ("PCG Marking White", (0.90, 0.90, 0.88, 1.0)),
    "yellow": ("PCG Marking Yellow", (0.95, 0.75, 0.10, 1.0)),
    "standard": ("PCG Marking White", (0.90, 0.90, 0.88, 1.0)),
}
MARK_RAISE_M = 0.004
DASH_ON_M, DASH_OFF_M = 3.0, 4.5


def _material(name, rgba):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        mat.diffuse_color = rgba
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = rgba
            bsdf.inputs["Roughness"].default_value = 0.9 if "Marking" not in name else 0.6
    return mat


# --------------------------------------------------------------------------- #
# Parsing                                                                       #
# --------------------------------------------------------------------------- #

def _f(el, name, default=0.0):
    v = el.get(name)
    return float(v) if v not in (None, "") else default


def _poly(el):
    return (_f(el, "a"), _f(el, "b"), _f(el, "c"), _f(el, "d"))


def _eval_poly(p, ds):
    a, b, c, d = p
    return a + b * ds + c * ds * ds + d * ds * ds * ds


def parse_xodr(path):
    """OpenDRIVE file -> {'roads': [...], 'junctions': [...], 'header': {...}}."""
    root = ET.parse(path).getroot()
    header = dict(root.find("header").attrib) if root.find("header") is not None else {}
    roads = []
    for r in root.findall("road"):
        road = {"id": r.get("id"), "name": r.get("name") or ("road " + r.get("id")),
                "length": _f(r, "length"), "junction": r.get("junction", "-1"),
                "geometry": [], "elevation": [], "lane_offset": [], "sections": []}
        pv = r.find("planView")
        for g in (pv.findall("geometry") if pv is not None else []):
            geo = {"s": _f(g, "s"), "x": _f(g, "x"), "y": _f(g, "y"), "hdg": _f(g, "hdg"),
                   "length": _f(g, "length")}
            child = list(g)[0] if len(g) else None
            kind = child.tag if child is not None else "line"
            geo["kind"] = kind
            if kind == "arc":
                geo["curvature"] = _f(child, "curvature")
            elif kind == "spiral":
                geo["curvStart"] = _f(child, "curvStart")
                geo["curvEnd"] = _f(child, "curvEnd")
            elif kind == "poly3":
                geo["poly"] = _poly(child)
            elif kind == "paramPoly3":
                geo["u"] = (_f(child, "aU"), _f(child, "bU"), _f(child, "cU"), _f(child, "dU"))
                geo["v"] = (_f(child, "aV"), _f(child, "bV"), _f(child, "cV"), _f(child, "dV"))
                geo["pRange"] = child.get("pRange", "normalized")
            road["geometry"].append(geo)
        ep = r.find("elevationProfile")
        for e in (ep.findall("elevation") if ep is not None else []):
            road["elevation"].append((_f(e, "s"), _poly(e)))
        lanes = r.find("lanes")
        if lanes is not None:
            for lo in lanes.findall("laneOffset"):
                road["lane_offset"].append((_f(lo, "s"), _poly(lo)))
            for sec in lanes.findall("laneSection"):
                section = {"s": _f(sec, "s"), "left": [], "right": [], "center": []}
                for side in ("left", "center", "right"):
                    side_el = sec.find(side)
                    if side_el is None:
                        continue
                    for ln in side_el.findall("lane"):
                        lane = {"id": int(ln.get("id")), "type": ln.get("type", "none"),
                                "width": [(_f(w, "sOffset"), _poly(w)) for w in ln.findall("width")],
                                "marks": [{"sOffset": _f(m, "sOffset"), "type": m.get("type", "none"),
                                           "color": m.get("color", "standard"),
                                           "width": _f(m, "width", 0.12)} for m in ln.findall("roadMark")]}
                        section[side].append(lane)
                section["left"].sort(key=lambda l: l["id"])            # +1, +2, ...
                section["right"].sort(key=lambda l: -l["id"])          # -1, -2, ...
                road["sections"].append(section)
        road["sections"].sort(key=lambda s: s["s"])
        roads.append(road)
    junctions = []
    for j in root.findall("junction"):
        junctions.append({"id": j.get("id"), "name": j.get("name", ""),
                          "connections": [{"incoming": c.get("incomingRoad"),
                                           "connecting": c.get("connectingRoad"),
                                           "contact": c.get("contactPoint")}
                                          for c in j.findall("connection")]})
    return {"header": header, "roads": roads, "junctions": junctions}


# --------------------------------------------------------------------------- #
# Geometry sampling                                                             #
# --------------------------------------------------------------------------- #

def _geometry_pose(geo, ds):
    """Pose (x, y, hdg) at arc length ds along one geometry element."""
    x0, y0, h0, L = geo["x"], geo["y"], geo["hdg"], geo["length"]
    kind = geo["kind"]
    if kind == "line":
        return x0 + ds * math.cos(h0), y0 + ds * math.sin(h0), h0
    if kind == "arc":
        k = geo["curvature"]
        if abs(k) < 1e-12:
            return x0 + ds * math.cos(h0), y0 + ds * math.sin(h0), h0
        h = h0 + k * ds
        return (x0 + (math.sin(h) - math.sin(h0)) / k, y0 - (math.cos(h) - math.cos(h0)) / k, h)
    if kind == "spiral":
        k0, k1 = geo["curvStart"], geo["curvEnd"]
        dk = (k1 - k0) / L if L > 0 else 0.0
        # numeric integration of the Euler spiral (midpoint rule, 0.25 m steps)
        n = max(1, int(math.ceil(ds / 0.25)))
        step = ds / n
        x, y, h = x0, y0, h0
        for i in range(n):
            sm = (i + 0.5) * step
            hm = h0 + k0 * sm + 0.5 * dk * sm * sm
            x += step * math.cos(hm)
            y += step * math.sin(hm)
        h = h0 + k0 * ds + 0.5 * dk * ds * ds
        return x, y, h
    if kind == "poly3":
        a, b, c, d = geo["poly"]
        # local u along heading, v = poly(u); approximate u by ds (standard practice for gentle curves)
        u = ds
        v = a + b * u + c * u * u + d * u * u * u
        dv = b + 2 * c * u + 3 * d * u * u
        x = x0 + u * math.cos(h0) - v * math.sin(h0)
        y = y0 + u * math.sin(h0) + v * math.cos(h0)
        return x, y, h0 + math.atan(dv)
    if kind == "paramPoly3":
        au, bu, cu, du = geo["u"]
        av, bv, cv, dv = geo["v"]
        p = ds if geo.get("pRange") == "arcLength" else (ds / L if L > 0 else 0.0)
        u = au + bu * p + cu * p * p + du * p * p * p
        v = av + bv * p + cv * p * p + dv * p * p * p
        dudp = bu + 2 * cu * p + 3 * du * p * p
        dvdp = bv + 2 * cv * p + 3 * dv * p * p
        x = x0 + u * math.cos(h0) - v * math.sin(h0)
        y = y0 + u * math.sin(h0) + v * math.cos(h0)
        return x, y, h0 + math.atan2(dvdp, dudp)
    raise ValueError("unknown geometry kind %r" % kind)


def road_pose(road, s):
    """Pose on the road reference line at s (clamped)."""
    geos = road["geometry"]
    if not geos:
        return 0.0, 0.0, 0.0
    s = min(max(s, 0.0), road["length"])
    geo = geos[0]
    for g in geos:
        if g["s"] <= s + 1e-9:
            geo = g
    return _geometry_pose(geo, min(s - geo["s"], geo["length"]))


def _record_at(records, s):
    """Cubic record (s0, poly) active at s from a sorted list, or None."""
    cur = None
    for s0, poly in records:
        if s0 <= s + 1e-9:
            cur = (s0, poly)
    return cur


def road_elevation(road, s):
    rec = _record_at(road["elevation"], s)
    return _eval_poly(rec[1], s - rec[0]) if rec else 0.0


def road_lane_offset(road, s):
    rec = _record_at(road["lane_offset"], s)
    return _eval_poly(rec[1], s - rec[0]) if rec else 0.0


def lane_width(lane, s_in_section):
    rec = _record_at(lane["width"], s_in_section)
    return max(0.0, _eval_poly(rec[1], s_in_section - rec[0])) if rec else 0.0


def lane_mark(lane, s_in_section):
    cur = None
    for m in lane["marks"]:
        if m["sOffset"] <= s_in_section + 1e-9:
            cur = m
    return cur


def section_samples(road, section, next_s, ds):
    """s values covering [section.s, next_s] at step ds (both ends included)."""
    s0, s1 = section["s"], min(next_s, road["length"])
    n = max(1, int(math.ceil((s1 - s0) / ds)))
    return [s0 + (s1 - s0) * i / n for i in range(n + 1)]


# --------------------------------------------------------------------------- #
# Mesh building                                                                 #
# --------------------------------------------------------------------------- #

class _MeshBuilder:
    def __init__(self):
        self.verts, self.faces, self.face_mats, self.mats = [], [], [], []

    def slot(self, name, rgba):
        mat = _material(name, rgba)
        if mat not in self.mats:
            self.mats.append(mat)
        return self.mats.index(mat)

    def strip(self, left_pts, right_pts, slot, on_mask=None):
        """Quad strip between two polylines of equal length (scene units)."""
        base = len(self.verts)
        for l, r in zip(left_pts, right_pts):
            self.verts.append(l)
            self.verts.append(r)
        for i in range(len(left_pts) - 1):
            if on_mask is not None and not on_mask[i]:
                continue
            a, b = base + 2 * i, base + 2 * i + 1
            self.faces.append((a, b, b + 2, a + 2))
            self.face_mats.append(slot)

    def to_mesh(self, name):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(self.verts, [], self.faces)
        for m in self.mats:
            mesh.materials.append(m)
        for poly, slot in zip(mesh.polygons, self.face_mats):
            poly.material_index = slot
        mesh.update()
        return mesh


def build_road_object(road, name_prefix, ds=1.0, scene=None, with_marks=True, z_offset_m=0.0):
    """Mesh object for one road (all lanes + markings). Returns (object, info).
    z_offset_m lifts/lowers the whole road (junction connectors are staggered
    so their overlapping surfaces don't z-fight)."""
    scene = scene or bpy.context.scene
    conv = lambda m: to_blender_length(m, "m", scene)
    mb = _MeshBuilder()
    refline, v_left_max, v_right_min = [], 0.0, 0.0
    lane_count = 0

    sections = road["sections"] or [{"s": 0.0, "left": [], "right": [], "center": []}]
    for si, sec in enumerate(sections):
        next_s = sections[si + 1]["s"] if si + 1 < len(sections) else road["length"]
        ss = section_samples(road, sec, next_s, ds)
        poses = [road_pose(road, s) for s in ss]
        zs = [road_elevation(road, s) for s in ss]
        offs = [road_lane_offset(road, s) for s in ss]
        if si == 0:
            refline = [(p[0], p[1], p[2], s) for p, s in zip(poses, ss)]
        else:
            refline += [(p[0], p[1], p[2], s) for p, s in zip(poses[1:], ss[1:])]

        def point(i, t, raise_m=0.0):
            x, y, h = poses[i]
            return Vector((conv(x - t * math.sin(h)), conv(y + t * math.cos(h)),
                           conv(zs[i] + raise_m + z_offset_m)))

        # lane borders per sample: t at lane-0 border, then outward per side
        for side, sign in (("left", 1.0), ("right", -1.0)):
            inner = [offs[i] for i in range(len(ss))]
            for lane in sec[side]:
                outer = []
                for i, s in enumerate(ss):
                    w = lane_width(lane, s - sec["s"])
                    outer.append(inner[i] + sign * w)
                mat_name, rgba = LANE_MATERIALS.get(lane["type"], LANE_MATERIALS["none"])
                slot = mb.slot(mat_name, rgba)
                a = [point(i, inner[i]) for i in range(len(ss))]
                b = [point(i, outer[i]) for i in range(len(ss))]
                if sign > 0:
                    mb.strip(b, a, slot)
                else:
                    mb.strip(a, b, slot)
                lane_count += 1
                if with_marks:
                    _add_marks(mb, lane, sec, ss, outer, point)
                v_left_max = max(v_left_max, max(outer) if sign > 0 else v_left_max)
                v_right_min = min(v_right_min, min(outer) if sign < 0 else v_right_min)
                inner = outer
        # centre line marks (lane 0)
        if with_marks:
            for lane in sec["center"]:
                _add_marks(mb, lane, sec, ss, offs, point)

    mesh = mb.to_mesh("%s.road%s" % (name_prefix, road["id"]))
    obj = bpy.data.objects.new(mesh.name, mesh)
    obj["pcg_refline"] = json.dumps([[round(x, 4), round(y, 4), round(h, 6), round(s, 3)]
                                     for x, y, h, s in refline])
    obj["pcg_v_left"] = v_left_max
    obj["pcg_v_right"] = v_right_min
    obj["pcg_xodr_road"] = road["id"]
    obj["pcg_xodr_junction"] = road["junction"]
    info = {"id": road["id"], "name": road["name"], "length_m": road["length"],
            "lanes": lane_count, "faces": len(mb.faces), "junction": road["junction"]}
    return obj, info


def _add_marks(mb, lane, sec, ss, border_t, point):
    """Thin raised strips along a lane's outer border where it has a roadMark."""
    for i in range(len(ss) - 1):
        pass
    marks = [lane_mark(lane, s - sec["s"]) for s in ss]
    if not any(m and m["type"] not in ("none", "") for m in marks):
        return
    m0 = next(m for m in marks if m)
    color = MARK_MATERIALS.get(m0["color"], MARK_MATERIALS["standard"])
    slot = mb.slot(*color)
    half = (m0["width"] or 0.12) / 2.0
    left = [point(i, border_t[i] + half, MARK_RAISE_M) for i in range(len(ss))]
    right = [point(i, border_t[i] - half, MARK_RAISE_M) for i in range(len(ss))]
    on = []
    for i in range(len(ss) - 1):
        m = marks[i]
        if not m or m["type"] in ("none", ""):
            on.append(False)
        elif m["type"].startswith("broken"):
            phase = (ss[i] % (DASH_ON_M + DASH_OFF_M))
            on.append(phase < DASH_ON_M)
        else:
            on.append(True)
    mb.strip(left, right, slot, on)


def build_network(xodr_path, name=None, ds=1.0, with_marks=True, collection=None):
    """Build every road of an OpenDRIVE file under an empty 'PCG <name>'.
    Rebuilding with the same name replaces the previous network. Returns
    (root_empty, [road infos])."""
    name = name or os.path.splitext(os.path.basename(xodr_path))[0]
    net = parse_xodr(xodr_path)
    scene = bpy.context.scene
    coll = collection or scene.collection
    root_name = ROADS_PREFIX + name
    root = bpy.data.objects.get(root_name)
    if root is not None:
        for child in list(root.children):
            mesh = child.data
            bpy.data.objects.remove(child, do_unlink=True)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        bpy.data.objects.remove(root, do_unlink=True)
    root = bpy.data.objects.new(root_name, None)
    root.empty_display_type = 'PLAIN_AXES'
    coll.objects.link(root)
    infos = []
    junction_index = {}
    for road in net["roads"]:
        z_off = 0.0
        if road["junction"] not in ("-1", "", None):
            # connecting roads overlap inside a junction: stagger them just
            # below the arms (2 mm each) so surfaces don't z-fight
            k = junction_index.get(road["junction"], 0)
            junction_index[road["junction"]] = k + 1
            z_off = -0.003 - 0.002 * k
        obj, info = build_road_object(road, root_name, ds, scene, with_marks, z_offset_m=z_off)
        coll.objects.link(obj)
        obj.parent = root
        infos.append(info)
    root[PCG_KEY] = json.dumps({"name": name, "layout": "roads", "xodr": os.path.abspath(xodr_path),
                                "roads": len(infos), "junctions": len(net["junctions"]), "ds": ds})
    return root, infos


# --------------------------------------------------------------------------- #
# OpenDRIVE writers (procedural networks)                                      #
# --------------------------------------------------------------------------- #

class _Xodr:
    """Minimal OpenDRIVE 1.6 document builder."""

    def __init__(self, name):
        self.name = name
        self.roads = []
        self.junctions = []
        self._next_id = 1

    def new_id(self):
        i = self._next_id
        self._next_id += 1
        return str(i)

    def add_road(self, name, geometries, lanes, junction="-1", elevation=None,
                 lane_offset=None, links=None, road_id=None):
        rid = road_id or self.new_id()
        length = sum(g["length"] for g in geometries)
        self.roads.append({"id": rid, "name": name, "length": length, "junction": junction,
                           "geometry": geometries, "lanes": lanes, "elevation": elevation or [],
                           "lane_offset": lane_offset or [], "links": links or {}})
        return rid

    def add_junction(self, name, connections):
        jid = self.new_id()
        self.junctions.append({"id": jid, "name": name, "connections": connections})
        return jid

    def to_xml(self):
        out = ['<?xml version="1.0" standalone="yes"?>',
               '<OpenDRIVE>',
               '  <header revMajor="1" revMinor="6" name="%s" version="1.00" date="2026-09-25" '
               'north="0" south="0" east="0" west="0" vendor="Blender-SML PCG"/>' % self.name]
        for r in self.roads:
            out.append('  <road name="%s" length="%.6f" id="%s" junction="%s">'
                       % (r["name"], r["length"], r["id"], r["junction"]))
            if r["links"]:
                out.append('    <link>')
                for key in ("predecessor", "successor"):
                    if key in r["links"]:
                        et, eid, cp = r["links"][key]
                        cp_attr = ' contactPoint="%s"' % cp if cp else ''
                        out.append('      <%s elementType="%s" elementId="%s"%s/>' % (key, et, eid, cp_attr))
                out.append('    </link>')
            out.append('    <planView>')
            for g in r["geometry"]:
                out.append('      <geometry s="%.6f" x="%.6f" y="%.6f" hdg="%.9f" length="%.6f">'
                           % (g["s"], g["x"], g["y"], g["hdg"], g["length"]))
                k = g["kind"]
                if k == "line":
                    out.append('        <line/>')
                elif k == "arc":
                    out.append('        <arc curvature="%.9f"/>' % g["curvature"])
                elif k == "spiral":
                    out.append('        <spiral curvStart="%.9f" curvEnd="%.9f"/>' % (g["curvStart"], g["curvEnd"]))
                elif k == "paramPoly3":
                    u, v = g["u"], g["v"]
                    out.append('        <paramPoly3 aU="%.9f" bU="%.9f" cU="%.9f" dU="%.9f" '
                               'aV="%.9f" bV="%.9f" cV="%.9f" dV="%.9f" pRange="normalized"/>'
                               % (u[0], u[1], u[2], u[3], v[0], v[1], v[2], v[3]))
                out.append('      </geometry>')
            out.append('    </planView>')
            if r["elevation"]:
                out.append('    <elevationProfile>')
                for s, (a, b, c, d) in r["elevation"]:
                    out.append('      <elevation s="%.6f" a="%.6f" b="%.9f" c="%.12f" d="%.15f"/>' % (s, a, b, c, d))
                out.append('    </elevationProfile>')
            out.append('    <lanes>')
            for s, (a, b, c, d) in r["lane_offset"]:
                out.append('      <laneOffset s="%.6f" a="%.6f" b="%.9f" c="%.12f" d="%.15f"/>' % (s, a, b, c, d))
            out.append('      <laneSection s="0.0">')
            for side in ("left", "center", "right"):
                lanes = r["lanes"].get(side, [])
                if not lanes:
                    continue
                out.append('        <%s>' % side)
                for ln in lanes:
                    out.append('          <lane id="%d" type="%s" level="false">' % (ln["id"], ln["type"]))
                    if ln.get("width") is not None:
                        out.append('            <width sOffset="0.0" a="%.6f" b="0.0" c="0.0" d="0.0"/>' % ln["width"])
                    if ln.get("mark"):
                        mtype, mcolor = ln["mark"]
                        out.append('            <roadMark sOffset="0.0" type="%s" weight="standard" color="%s" width="0.12"/>'
                                   % (mtype, mcolor))
                    out.append('          </lane>')
                out.append('        </%s>' % side)
            out.append('      </laneSection>')
            out.append('    </lanes>')
            out.append('  </road>')
        for j in self.junctions:
            out.append('  <junction id="%s" name="%s">' % (j["id"], j["name"]))
            for i, c in enumerate(j["connections"]):
                out.append('    <connection id="%d" incomingRoad="%s" connectingRoad="%s" contactPoint="%s">'
                           % (i, c["incoming"], c["connecting"], c["contact"]))
                out.append('      <laneLink from="%d" to="%d"/>' % (c["from"], c["to"]))
                out.append('    </connection>')
            out.append('  </junction>')
        out.append('</OpenDRIVE>')
        return "\n".join(out) + "\n"


def _two_way_lanes(lane_w=3.5, lanes_per_dir=1, sidewalk=2.0):
    """Lane dict for a two-way road with `lanes_per_dir` driving lanes each side."""
    left, right = [], []
    for i in range(1, lanes_per_dir + 1):
        border_mark = ("solid", "white") if i == lanes_per_dir and not sidewalk else ("broken", "white")
        left.append({"id": i, "type": "driving", "width": lane_w, "mark": border_mark})
        right.append({"id": -i, "type": "driving", "width": lane_w, "mark": border_mark})
    if sidewalk:
        left[-1]["mark"] = ("solid", "white")
        right[-1]["mark"] = ("solid", "white")
        left.append({"id": lanes_per_dir + 1, "type": "sidewalk", "width": sidewalk, "mark": None})
        right.append({"id": -(lanes_per_dir + 1), "type": "sidewalk", "width": sidewalk, "mark": None})
    center = [{"id": 0, "type": "none", "width": None, "mark": ("solid", "yellow")}]
    return {"left": left, "center": center, "right": right}


def _one_lane(lane_w=3.5):
    """A single driving lane centred on the reference line (connecting roads)."""
    return ({"left": [], "center": [{"id": 0, "type": "none", "width": None, "mark": None}],
             "right": [{"id": -1, "type": "driving", "width": lane_w, "mark": None}]},
            [(0.0, (lane_w / 2.0, 0.0, 0.0, 0.0))])


def _chain(start, elements):
    """Geometry elements with (kind, length, params) chained from a start pose."""
    x, y, h = start
    s = 0.0
    geos = []
    for el in elements:
        geo = dict(el)
        geo.update({"s": s, "x": x, "y": y, "hdg": h})
        geos.append(geo)
        x, y, h = _geometry_pose(geo, geo["length"])
        s += geo["length"]
    return geos, (x, y, h)


def _hermite(p0, p1):
    """paramPoly3 (normalized) joining pose p0 to pose p1 with matching tangents."""
    x0, y0, h0 = p0
    x1, y1, h1 = p1
    dx, dy = x1 - x0, y1 - y0
    ex = dx * math.cos(-h0) - dy * math.sin(-h0)
    ey = dx * math.sin(-h0) + dy * math.cos(-h0)
    L = math.hypot(ex, ey)
    dh = h1 - h0
    t0 = (L, 0.0)
    t1 = (L * math.cos(dh), L * math.sin(dh))
    bu, bv = t0
    cu = 3 * ex - 2 * t0[0] - t1[0]
    cv = 3 * ey - 2 * t0[1] - t1[1]
    du = -2 * ex + t0[0] + t1[0]
    dv = -2 * ey + t0[1] + t1[1]
    # arc length by fine sampling
    length, px, py = 0.0, 0.0, 0.0
    for i in range(1, 65):
        p = i / 64.0
        u = bu * p + cu * p * p + du * p ** 3
        v = bv * p + cv * p * p + dv * p ** 3
        length += math.hypot(u - px, v - py)
        px, py = u, v
    return {"kind": "paramPoly3", "u": (0.0, bu, cu, du), "v": (0.0, bv, cv, dv),
            "pRange": "normalized", "length": length}


def _intersection(doc, name, arms, lane_w, J):
    """Junction from arms: list of (road_id, contact, pose_outward). Adds the
    connecting roads (straight + turns) and the junction record."""
    conns = []
    for a in arms:
        for b in arms:
            if a is b:
                continue
            rid_a, contact_a, (ax, ay, ah) = a
            rid_b, contact_b, (bx, by, bh) = b
            na = (-math.sin(ah), math.cos(ah))
            nb = (-math.sin(bh), math.cos(bh))
            q_in = (ax + lane_w / 2 * na[0], ay + lane_w / 2 * na[1], ah + math.pi)   # heading into the junction
            q_out = (bx - lane_w / 2 * nb[0], by - lane_w / 2 * nb[1], bh)
            dh = (bh - (ah + math.pi) + math.pi) % (2 * math.pi) - math.pi
            if abs(dh) < 1e-6:
                L = math.hypot(q_out[0] - q_in[0], q_out[1] - q_in[1])
                geos, _ = _chain(q_in, [{"kind": "line", "length": L}])
                kind = "straight"
            else:
                geos = [dict(_hermite(q_in, q_out), s=0.0, x=q_in[0], y=q_in[1], hdg=q_in[2])]
                kind = "left" if dh > 0 else "right"
            lanes, off = _one_lane(lane_w)
            in_lane = 1 if contact_a == "start" else -1
            out_lane = -1 if contact_b == "start" else 1
            cid = doc.add_road("%s %s->%s %s" % (name, rid_a, rid_b, kind), geos, lanes,
                               junction="__J__", lane_offset=off,
                               links={"predecessor": ("road", rid_a, contact_a),
                                      "successor": ("road", rid_b, contact_b)})
            conns.append({"incoming": rid_a, "connecting": cid, "contact": "start",
                          "from": in_lane, "to": -1, "_out": (rid_b, out_lane)})
    jid = doc.add_junction(name, conns)
    for r in doc.roads:
        if r["junction"] == "__J__":
            r["junction"] = jid
    for rid, contact, pose in arms:
        road = next(r for r in doc.roads if r["id"] == rid)
        key = "predecessor" if contact == "start" else "successor"
        road["links"][key] = ("junction", jid, None)
    return jid


def make_network(kind, lane_w=3.5, lanes_per_dir=1, sidewalk=2.0, arm_length=80.0,
                 blocks=(2, 2), block_length=120.0, radius=60.0, seed=0):
    """OpenDRIVE document for a procedural network kind."""
    doc = _Xodr("PCG %s" % kind)
    J = lane_w * lanes_per_dir + sidewalk + 1.0       # junction half-size
    lanes = _two_way_lanes(lane_w, lanes_per_dir, sidewalk)

    if kind == "straight":
        geos, _ = _chain((0.0, 0.0, 0.0), [{"kind": "line", "length": 200.0}])
        doc.add_road("main street", geos, lanes)

    elif kind == "curvy":
        elements = [
            {"kind": "line", "length": 40.0},
            {"kind": "spiral", "length": 30.0, "curvStart": 0.0, "curvEnd": 1 / 60.0},
            {"kind": "arc", "length": 70.0, "curvature": 1 / 60.0},
            {"kind": "spiral", "length": 30.0, "curvStart": 1 / 60.0, "curvEnd": 0.0},
            {"kind": "line", "length": 30.0},
            {"kind": "spiral", "length": 25.0, "curvStart": 0.0, "curvEnd": -1 / 45.0},
            {"kind": "arc", "length": 60.0, "curvature": -1 / 45.0},
            {"kind": "spiral", "length": 25.0, "curvStart": -1 / 45.0, "curvEnd": 0.0},
            {"kind": "line", "length": 50.0},
        ]
        geos, _ = _chain((0.0, 0.0, 0.0), elements)
        L = sum(g["length"] for g in geos)
        # gentle hill: z = 6 sin(pi s / L)  approximated piecewise by cubics
        elev = []
        n = 8
        for i in range(n):
            s0, s1 = L * i / n, L * (i + 1) / n
            z0, z1 = 6 * math.sin(math.pi * s0 / L), 6 * math.sin(math.pi * s1 / L)
            g0 = 6 * math.pi / L * math.cos(math.pi * s0 / L)
            g1 = 6 * math.pi / L * math.cos(math.pi * s1 / L)
            h = s1 - s0
            c = (3 * (z1 - z0) - (2 * g0 + g1) * h) / (h * h)
            d = (2 * (z0 - z1) + (g0 + g1) * h) / (h ** 3)
            elev.append((s0, (z0, g0, c, d)))
        doc.add_road("country road", geos, lanes, elevation=elev)

    elif kind == "crossroads":
        arms = []
        for label, hdg in (("east", 0.0), ("north", math.pi / 2), ("west", math.pi), ("south", -math.pi / 2)):
            x0, y0 = J * math.cos(hdg), J * math.sin(hdg)
            geos, _ = _chain((x0, y0, hdg), [{"kind": "line", "length": arm_length}])
            rid = doc.add_road("%s arm" % label, geos, lanes)
            arms.append((rid, "start", (x0, y0, hdg)))
        _intersection(doc, "crossroads", arms, lane_w, J)

    elif kind == "grid":
        nx, ny = blocks[0] + 1, blocks[1] + 1
        node = {}
        # roads between neighbouring intersections (E-W then N-S)
        arms_at = {(i, j): [] for i in range(nx) for j in range(ny)}
        for j in range(ny):
            for i in range(nx - 1):
                x0, y0 = i * block_length + J, j * block_length
                L = block_length - 2 * J
                geos, end = _chain((x0, y0, 0.0), [{"kind": "line", "length": L}])
                rid = doc.add_road("street E%d-%d" % (i, j), geos, lanes)
                arms_at[(i, j)].append((rid, "start", (x0, y0, 0.0)))
                arms_at[(i + 1, j)].append((rid, "end", (end[0], end[1], end[2] + math.pi)))
        for i in range(nx):
            for j in range(ny - 1):
                x0, y0 = i * block_length, j * block_length + J
                L = block_length - 2 * J
                geos, end = _chain((x0, y0, math.pi / 2), [{"kind": "line", "length": L}])
                rid = doc.add_road("avenue N%d-%d" % (i, j), geos, lanes)
                arms_at[(i, j)].append((rid, "start", (x0, y0, math.pi / 2)))
                arms_at[(i, j + 1)].append((rid, "end", (end[0], end[1], end[2] + math.pi)))
        for key, arms in arms_at.items():
            if len(arms) >= 2:
                _intersection(doc, "junction %d,%d" % key, arms, lane_w, J)

    elif kind == "ring":
        n = 4
        seg = 2 * math.pi * radius / n
        elements = [{"kind": "arc", "length": seg, "curvature": 1 / radius}] * n
        geos, _ = _chain((radius, 0.0, math.pi / 2), elements)
        doc.add_road("ring road", geos, lanes)
    else:
        raise ValueError("unknown network kind %r" % kind)
    return doc


NETWORK_KINDS = ("straight", "curvy", "crossroads", "grid", "ring")


def write_xodr(kind, path, **kw):
    doc = make_network(kind, **kw)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(doc.to_xml())
    return {"path": path, "roads": len(doc.roads), "junctions": len(doc.junctions)}


# --------------------------------------------------------------------------- #
# Operators                                                                     #
# --------------------------------------------------------------------------- #

class OBJECT_OT_pcg_roads((bpy.types.Operator if bpy is not None else object)):
    """Build a road network from an OpenDRIVE (.xodr) file: one mesh per road with lanes and markings"""
    bl_idname = "object.pcg_roads"
    bl_label = "Road Network from OpenDRIVE"
    bl_options = {'REGISTER', 'UNDO'}

    if bpy is not None:
        filepath: bpy.props.StringProperty(subtype='FILE_PATH')
        filter_glob: bpy.props.StringProperty(default="*.xodr", options={'HIDDEN'})
        name: bpy.props.StringProperty(name="Name", default="")
        ds: bpy.props.FloatProperty(name="Sample Step (m)", default=1.0, min=0.05)
        with_marks: bpy.props.BoolProperty(name="Road Markings", default=True)

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(path):
            self.report({'ERROR'}, "no such file: %s" % path)
            return {'CANCELLED'}
        root, infos = build_network(path, self.name or None, self.ds, self.with_marks)
        for o in context.selected_objects:
            o.select_set(False)
        root.select_set(True)
        context.view_layer.objects.active = root
        self.report({'INFO'}, "OpenDRIVE: %d road%s, %d faces" % (
            len(infos), "" if len(infos) == 1 else "s", sum(i["faces"] for i in infos)))
        return {'FINISHED'}


class OBJECT_OT_pcg_roads_example((bpy.types.Operator if bpy is not None else object)):
    """Generate a procedural OpenDRIVE network (straight / curvy / crossroads / grid / ring) and build it"""
    bl_idname = "object.pcg_roads_example"
    bl_label = "Procedural Road Network"
    bl_options = {'REGISTER', 'UNDO'}

    if bpy is not None:
        kind: bpy.props.EnumProperty(name="Network", items=[(k, k.capitalize(), "") for k in NETWORK_KINDS], default='crossroads')
        lanes_per_dir: bpy.props.IntProperty(name="Lanes per Direction", default=1, min=1, max=4)
        lane_width: bpy.props.FloatProperty(name="Lane Width (m)", default=3.5, min=1.0)
        sidewalk: bpy.props.FloatProperty(name="Sidewalk (m)", default=2.0, min=0.0)
        blocks: bpy.props.IntVectorProperty(name="Grid Blocks", size=2, default=(2, 2), min=1, max=8)
        block_length: bpy.props.FloatProperty(name="Block Length (m)", default=120.0, min=20.0)
        ds: bpy.props.FloatProperty(name="Sample Step (m)", default=1.0, min=0.05)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        path = os.path.join(bpy.app.tempdir or os.path.expanduser("~"), "pcg_%s.xodr" % self.kind)
        write_xodr(self.kind, path, lane_w=self.lane_width, lanes_per_dir=self.lanes_per_dir,
                   sidewalk=self.sidewalk, blocks=tuple(self.blocks), block_length=self.block_length)
        root, infos = build_network(path, self.kind, self.ds)
        for o in context.selected_objects:
            o.select_set(False)
        root.select_set(True)
        context.view_layer.objects.active = root
        self.report({'INFO'}, "%s: %d roads (%s)" % (self.kind, len(infos), path))
        return {'FINISHED'}


classes = (OBJECT_OT_pcg_roads, OBJECT_OT_pcg_roads_example) if bpy is not None else ()


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


# --------------------------------------------------------------------------- #
# Export: Blender objects -> OpenDRIVE                                          #
# --------------------------------------------------------------------------- #
#
# Any curve (Bezier / poly / NURBS), mesh edge chain, or PCG road object
# becomes an OpenDRIVE road: the object is sampled into a polyline (metres),
# consecutive samples are joined by `paramPoly3` Hermite elements (C1 smooth)
# or `line` elements where straight, z gives the elevation profile. Lanes come
# from the object's custom properties (`xodr_lanes_per_dir`, `xodr_lane_width`,
# `xodr_sidewalk`) or the export defaults. Road ends that meet (within
# `junction_radius`) are trimmed back and joined by a junction with all
# straight and turning connecting roads, exactly like the generators.

XODR_PROPS = ("xodr_lanes_per_dir", "xodr_lane_width", "xodr_sidewalk", "xodr_name")


def _scene_to_m(scene=None):
    scene = scene or bpy.context.scene
    from bl_ui.sysml_units import scale_length
    return scale_length(scene)


def polyline_of_object(obj, depsgraph=None, resample_m=None):
    """World-space polyline [(x, y, z) metres] along a curve, a mesh edge
    chain or a PCG road (its stored reference line). Returns [] if none."""
    sl = _scene_to_m()
    ref = obj.get("pcg_refline")
    if ref:
        pts = json.loads(ref) if isinstance(ref, str) else list(ref)
        road_pts = [(p[0], p[1], 0.0) for p in pts]
        return _resample(road_pts, resample_m) if resample_m else road_pts
    depsgraph = depsgraph or bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(depsgraph)
    if obj.type == 'CURVE':
        mesh = ev.to_mesh()
    elif obj.type == 'MESH':
        mesh = ev.data
    else:
        return []
    verts = [ev.matrix_world @ v.co for v in mesh.vertices]
    edges = [(e.vertices[0], e.vertices[1]) for e in mesh.edges]
    chain = _edge_chain(len(verts), edges)
    if obj.type == 'CURVE':
        ev.to_mesh_clear()
    pts = [(verts[i].x * sl, verts[i].y * sl, verts[i].z * sl) for i in chain]
    # drop duplicates
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-6:
            out.append(p)
    return _resample(out, resample_m) if resample_m else out


def _edge_chain(nverts, edges):
    """Order vertices along an edge chain (open: start at a degree-1 vertex)."""
    if not edges:
        return list(range(nverts))
    adj = {}
    for a, b in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    start = next((v for v, n in adj.items() if len(n) == 1), edges[0][0])
    chain, prev, cur = [start], None, start
    while True:
        nxt = [n for n in adj.get(cur, []) if n != prev]
        if not nxt or nxt[0] in chain:
            break
        prev, cur = cur, nxt[0]
        chain.append(cur)
    return chain


def _resample(pts, step):
    """Polyline resampled every `step` metres (first and last points kept)."""
    if len(pts) < 2 or not step:
        return pts
    out = [pts[0]]
    since_last = 0.0          # distance travelled since the last emitted sample
    for a, b in zip(pts, pts[1:]):
        seg = math.dist(a[:2], b[:2])
        if seg <= 1e-9:
            continue
        pos = 0.0
        while since_last + (seg - pos) >= step - 1e-9:
            pos += step - since_last
            t = pos / seg
            out.append(tuple(a[i] + (b[i] - a[i]) * t for i in range(3)))
            since_last = 0.0
        since_last += seg - pos
    if math.dist(out[-1][:2], pts[-1][:2]) > step * 0.25:
        out.append(pts[-1])
    return out


def _trim(pts, start_m, end_m):
    """Cut `start_m` off the beginning and `end_m` off the end of a polyline."""
    def cut_front(p, d):
        if d <= 0:
            return p
        out = list(p)
        while len(out) > 1:
            seg = math.dist(out[0][:2], out[1][:2])
            if seg > d:
                t = d / seg
                out[0] = tuple(out[0][i] + (out[1][i] - out[0][i]) * t for i in range(3))
                return out
            d -= seg
            out.pop(0)
        return out
    pts = cut_front(pts, start_m)
    pts = list(reversed(cut_front(list(reversed(pts)), end_m)))
    return pts


def _poses(pts):
    """(x, y, hdg) at every polyline vertex with averaged tangents."""
    n = len(pts)
    out = []
    for i in range(n):
        a = pts[max(i - 1, 0)]
        b = pts[min(i + 1, n - 1)]
        out.append((pts[i][0], pts[i][1], math.atan2(b[1] - a[1], b[0] - a[0])))
    return out


def _geometry_from_polyline(pts, straight_tol=1e-3):
    """OpenDRIVE geometry elements for a polyline: Hermite paramPoly3 between
    samples (line when the headings match). Returns (geometries, s_of_vertex)."""
    poses = _poses(pts)
    geos, s_vertex, s = [], [0.0], 0.0
    for p0, p1 in zip(poses, poses[1:]):
        L = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if L <= 1e-9:
            s_vertex.append(s)
            continue
        dh = abs((p1[2] - p0[2] + math.pi) % (2 * math.pi) - math.pi)
        chord_h = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
        if dh < straight_tol and abs((chord_h - p0[2] + math.pi) % (2 * math.pi) - math.pi) < straight_tol:
            geo = {"kind": "line", "length": L, "s": s, "x": p0[0], "y": p0[1], "hdg": p0[2]}
        else:
            geo = _hermite(p0, p1)
            geo.update({"s": s, "x": p0[0], "y": p0[1], "hdg": p0[2]})
        geos.append(geo)
        s += geo["length"]
        s_vertex.append(s)
    return geos, s_vertex


def _elevation_from_polyline(pts, s_vertex):
    """Piecewise cubic z(s) records from vertex heights (Hermite with finite-difference slopes)."""
    n = len(pts)
    if n < 2:
        return []
    zs = [p[2] for p in pts]
    if max(zs) - min(zs) < 1e-4:
        return [(0.0, (zs[0], 0.0, 0.0, 0.0))]
    slopes = []
    for i in range(n):
        i0, i1 = max(i - 1, 0), min(i + 1, n - 1)
        ds = s_vertex[i1] - s_vertex[i0]
        slopes.append((zs[i1] - zs[i0]) / ds if ds > 1e-9 else 0.0)
    recs = []
    for i in range(n - 1):
        h = s_vertex[i + 1] - s_vertex[i]
        if h <= 1e-9:
            continue
        z0, z1, g0, g1 = zs[i], zs[i + 1], slopes[i], slopes[i + 1]
        c = (3 * (z1 - z0) - (2 * g0 + g1) * h) / (h * h)
        d = (2 * (z0 - z1) + (g0 + g1) * h) / (h ** 3)
        recs.append((s_vertex[i], (z0, g0, c, d)))
    return recs


def _lanes_for(obj, defaults):
    lpd = int(obj.get("xodr_lanes_per_dir", defaults["lanes_per_dir"]))
    lw = float(obj.get("xodr_lane_width", defaults["lane_width"]))
    sw = float(obj.get("xodr_sidewalk", defaults["sidewalk"]))
    return _two_way_lanes(lw, lpd, sw), lw, lpd, sw


def export_xodr(objects, path, lanes_per_dir=1, lane_width=3.5, sidewalk=2.0,
                junction_radius=0.0, resample_m=2.0, name=None):
    """Write the selected curve / mesh-chain / PCG-road objects as an OpenDRIVE
    file. Road ends within `junction_radius` metres of each other (0 = auto:
    junction half-size + 1) form junctions. Returns a report dict."""
    defaults = {"lanes_per_dir": lanes_per_dir, "lane_width": lane_width, "sidewalk": sidewalk}
    name = name or os.path.splitext(os.path.basename(path))[0]
    doc = _Xodr(name)
    roads = []
    for obj in objects:
        pts = polyline_of_object(obj, resample_m=resample_m)
        if len(pts) < 2:
            continue
        lanes, lw, lpd, sw = _lanes_for(obj, defaults)
        roads.append({"obj": obj, "pts": pts, "lanes": lanes, "lw": lw, "lpd": lpd, "sw": sw,
                      "J": lw * lpd + sw + 1.0, "trim": [0.0, 0.0], "junction": [None, None]})
    if not roads:
        raise ValueError("no curve, mesh chain or road objects to export")

    # junction clusters: road ends close together
    ends = []
    for ri, r in enumerate(roads):
        ends.append((ri, 0, r["pts"][0]))
        ends.append((ri, 1, r["pts"][-1]))
    clusters = []
    radius = junction_radius or (max(r["J"] for r in roads) + 1.0)
    used = set()
    for i, (ri, ei, p) in enumerate(ends):
        if i in used:
            continue
        group = [i]
        for j, (rj, ej, q) in enumerate(ends):
            if j != i and j not in used and math.dist(p[:2], q[:2]) <= radius and rj != ri:
                group.append(j)
        if len(group) >= 2:
            used.update(group)
            clusters.append(group)

    junction_arms = []   # (centre, [(ri, ei)])
    for group in clusters:
        cx = sum(ends[g][2][0] for g in group) / len(group)
        cy = sum(ends[g][2][1] for g in group) / len(group)
        J = max(roads[ends[g][0]]["J"] for g in group)
        for g in group:
            ri, ei, p = ends[g]
            # trim so the road stops at the junction edge (distance J from the centre)
            d_end = math.dist(p[:2], (cx, cy))
            roads[ri]["trim"][ei] = max(0.0, J - d_end) if d_end < J else 0.0
            # if the end is inside the junction square, cut back to its edge
            if d_end < J:
                roads[ri]["trim"][ei] = J - d_end
            roads[ri]["junction"][ei] = len(junction_arms)
        junction_arms.append(((cx, cy, J), [(ends[g][0], ends[g][1]) for g in group]))

    # emit roads
    for r in roads:
        pts = _trim(r["pts"], r["trim"][0], r["trim"][1])
        if len(pts) < 2:
            continue
        geos, s_vertex = _geometry_from_polyline(pts)
        elev = _elevation_from_polyline(pts, s_vertex)
        rid = doc.add_road(r["obj"].get("xodr_name", r["obj"].name), geos, r["lanes"], elevation=elev)
        r["id"], r["geos"] = rid, geos

    # junctions
    jinfo = []
    for k, ((cx, cy, J), arms) in enumerate(junction_arms):
        arm_list = []
        for ri, ei in arms:
            r = roads[ri]
            if "id" not in r:
                continue
            road_doc = next(x for x in doc.roads if x["id"] == r["id"])
            if ei == 0:
                g = r["geos"][0]
                arm_list.append((r["id"], "start", (g["x"], g["y"], g["hdg"])))
            else:
                g = r["geos"][-1]
                x, y, h = _geometry_pose(g, g["length"])
                arm_list.append((r["id"], "end", (x, y, h + math.pi)))
        if len(arm_list) >= 2:
            lw = max(roads[ri]["lw"] for ri, _ in arms)
            jid = _intersection(doc, "junction %d" % (k + 1), arm_list, lw, J)
            jinfo.append({"id": jid, "centre": (round(cx, 2), round(cy, 2)), "arms": len(arm_list)})

    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(doc.to_xml())
    return {"path": path, "roads": len([r for r in roads if "id" in r]),
            "connecting_roads": len(doc.roads) - len([r for r in roads if "id" in r]),
            "junctions": jinfo, "total_length_m": round(sum(x["length"] for x in doc.roads), 2),
            "objects": [r["obj"].name for r in roads if "id" in r]}


class OBJECT_OT_pcg_export_xodr((bpy.types.Operator if bpy is not None else object)):
    """Export the selected curves / edge chains / roads as an OpenDRIVE (.xodr) road network"""
    bl_idname = "object.pcg_export_xodr"
    bl_label = "Export OpenDRIVE"
    bl_options = {'REGISTER'}

    if bpy is not None:
        filepath: bpy.props.StringProperty(subtype='FILE_PATH')
        filter_glob: bpy.props.StringProperty(default="*.xodr", options={'HIDDEN'})
        lanes_per_dir: bpy.props.IntProperty(name="Lanes per Direction", default=1, min=1, max=4)
        lane_width: bpy.props.FloatProperty(name="Lane Width (m)", default=3.5, min=1.0)
        sidewalk: bpy.props.FloatProperty(name="Sidewalk (m)", default=2.0, min=0.0)
        junction_radius: bpy.props.FloatProperty(name="Junction Radius (m)", default=0.0, min=0.0,
                                                 description="Road ends closer than this form a junction (0 = automatic)")
        resample: bpy.props.FloatProperty(name="Sample Step (m)", default=2.0, min=0.1)

    @classmethod
    def poll(cls, context):
        return any(o.type in ('CURVE', 'MESH') for o in context.selected_objects)

    def invoke(self, context, event):
        if not self.filepath:
            self.filepath = "roads.xodr"
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        objs = [o for o in context.selected_objects if o.type in ('CURVE', 'MESH')]
        rep = export_xodr(objs, bpy.path.abspath(self.filepath), self.lanes_per_dir, self.lane_width,
                          self.sidewalk, self.junction_radius, self.resample)
        self.report({'INFO'}, "OpenDRIVE: %d roads, %d junctions -> %s" % (
            rep["roads"], len(rep["junctions"]), os.path.basename(rep["path"])))
        return {'FINISHED'}


if bpy is not None:
    classes = classes + (OBJECT_OT_pcg_export_xodr,)
