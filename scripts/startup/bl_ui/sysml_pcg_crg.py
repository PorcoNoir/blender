# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""OpenCRG export of PCG surfaces.

OpenCRG (Curved Regular Grid, http://www.opencrg.org) describes a road
surface as heights z(u, v) on a regular grid along a reference line: u runs
along the line, v across it (positive to the left). This module samples any
evaluated Blender surface — a PCG terrain, an OpenDRIVE road mesh built by
`sysml_pcg_roads`, or an arbitrary mesh — by casting rays down onto it and
writes the ASCII ``.crg`` file:

    $CT                          comment block
    $ROAD_CRG                    reference line + grid parameters (metres, rad)
    $KD_Definition               data columns (#:LRFI = ASCII, 10-char fields)
    $$$$...                      start of data, one record per u step

The reference line is straight by default (through the surface's centre along
+X) or a polyline of (x, y) metres — for a road it is the road's own reference
line stored on the object by `sysml_pcg_roads` (``pcg_refline``). Curved lines
emit the ``reference line phi`` column. All values are converted to metres
with the scene's unit scale (PCG scenes are usually millimetre-based).

API: `export_crg(obj, filepath, ...)`, `read_crg(filepath)` (for round-trip
checks / import), operator `object.pcg_export_crg`, MCP `blender_pcg_export_crg`.
"""

import json
import math
import os

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from bl_ui.sysml_units import scale_length

CRG_FORMAT_ASCII = "#:LRFI"     # ASCII, 10-character fields, 8 per 80-column line
FIELD_W = 10
FIELDS_PER_LINE = 8


# --------------------------------------------------------------------------- #
# Reference line                                                                #
# --------------------------------------------------------------------------- #

def _resample_polyline(points, du):
    """(x, y) metres polyline -> list of (u, x, y, phi) every `du` metres."""
    if len(points) < 2:
        raise ValueError("reference line needs at least two points")
    seg = []
    total = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        L = math.hypot(x1 - x0, y1 - y0)
        if L <= 1e-12:
            continue
        seg.append((total, L, x0, y0, math.atan2(y1 - y0, x1 - x0)))
        total += L
    out = []
    n = int(math.floor(total / du + 1e-9))
    si = 0
    for i in range(n + 1):
        u = i * du
        while si + 1 < len(seg) and u > seg[si][0] + seg[si][1] + 1e-9:
            si += 1
        s0, L, x0, y0, phi = seg[si]
        t = min(max(u - s0, 0.0), L)
        out.append((u, x0 + t * math.cos(phi), y0 + t * math.sin(phi), phi))
    return out


def _straight_line(lo, hi):
    """Reference line through the bounds centre along +X (metres)."""
    cy = (lo.y + hi.y) / 2.0
    return [(lo.x, cy), (hi.x, cy)]


def _evaluated_bounds(obj, depsgraph):
    ev = obj.evaluated_get(depsgraph)
    lo = Vector((1e30, 1e30, 1e30))
    hi = Vector((-1e30, -1e30, -1e30))
    for c in ev.bound_box:
        p = ev.matrix_world @ Vector(c)
        lo.x, lo.y, lo.z = min(lo.x, p.x), min(lo.y, p.y), min(lo.z, p.z)
        hi.x, hi.y, hi.z = max(hi.x, p.x), max(hi.y, p.y), max(hi.z, p.z)
    return lo, hi


# --------------------------------------------------------------------------- #
# Export                                                                        #
# --------------------------------------------------------------------------- #

def sample_surface(obj, refline_m, u_increment, v_right, v_left, v_increment, depsgraph=None):
    """Heights z(u, v) in metres by ray casting onto `obj`'s evaluated surface.

    Returns (u_samples, v_values, rows, misses) where rows[i][j] is the height
    at u_samples[i] / v_values[j] (None where nothing was hit).
    """
    scene = bpy.context.scene
    depsgraph = depsgraph or bpy.context.evaluated_depsgraph_get()
    sl = scale_length(scene)                 # Blender unit -> metres
    to_bu = lambda m: m / sl
    bvh = BVHTree.FromObject(obj, depsgraph)
    ev = obj.evaluated_get(depsgraph)
    inv = ev.matrix_world.inverted()
    lo, hi = _evaluated_bounds(obj, depsgraph)
    top = hi.z + (hi.z - lo.z) + to_bu(1.0)
    span = (top - lo.z) + to_bu(1.0)

    u_samples = _resample_polyline(refline_m, u_increment)
    nv = int(round((v_left - v_right) / v_increment))
    v_values = [v_right + j * v_increment for j in range(nv + 1)]
    rows, misses = [], 0
    down = inv.to_3x3() @ Vector((0.0, 0.0, -1.0))
    for (u, x, y, phi) in u_samples:
        nx, ny = -math.sin(phi), math.cos(phi)       # left normal
        row = []
        for v in v_values:
            px, py = x + v * nx, y + v * ny
            origin = inv @ Vector((to_bu(px), to_bu(py), top))
            hit, normal, index, dist = bvh.ray_cast(origin, down, span)
            if hit is None:
                row.append(None)
                misses += 1
            else:
                row.append((ev.matrix_world @ hit).z * sl)
        rows.append(row)
    return u_samples, v_values, rows, misses


def _fmt(value):
    if value is None:
        return " " * FIELD_W
    s = "%*.4f" % (FIELD_W, value)
    if len(s) > FIELD_W:
        s = "%*.3e" % (FIELD_W, value)
    return s[:FIELD_W]


def export_crg(obj, filepath, refline_m=None, u_increment=0.5, v_increment=0.5,
               v_left=None, v_right=None, comment="", fill_missing=True):
    """Write `obj`'s surface as an OpenCRG file. Returns a report dict.

    refline_m: [(x, y), ...] metres in scene space (None = straight line
    through the centre along +X). v_left / v_right: lateral extent in metres
    (None = the surface's extent). Values are metres / radians in the file.
    """
    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()
    sl = scale_length(scene)
    lo, hi = _evaluated_bounds(obj, depsgraph)
    lo_m, hi_m = lo * sl, hi * sl
    if refline_m is None:
        refline_m = _straight_line(lo_m, hi_m)
        if v_left is None:
            v_left = (hi_m.y - lo_m.y) / 2.0
        if v_right is None:
            v_right = -(hi_m.y - lo_m.y) / 2.0
    else:
        if v_left is None:
            v_left = 2.0
        if v_right is None:
            v_right = -2.0
    v_left = math.floor(v_left / v_increment) * v_increment
    v_right = math.ceil(v_right / v_increment) * v_increment
    if v_left <= v_right:
        raise ValueError("v_left must be greater than v_right")

    u_samples, v_values, rows, misses = sample_surface(
        obj, refline_m, u_increment, v_right, v_left, v_increment, depsgraph)
    if fill_missing:
        for row in rows:
            last = next((z for z in row if z is not None), 0.0)
            for j, z in enumerate(row):
                if z is None:
                    row[j] = last
                else:
                    last = z
    curved = any(abs(u[3] - u_samples[0][3]) > 1e-9 for u in u_samples)

    start_u, start_x, start_y, start_phi = u_samples[0]
    end_u, end_x, end_y, end_phi = u_samples[-1]
    lines = []
    lines.append("$CT")
    lines.append("OpenCRG surface exported by Blender-SML PCG from object '%s'" % obj.name)
    if comment:
        lines.append(comment)
    lines.append("$")
    lines.append("$ROAD_CRG")
    lines.append("REFERENCE_LINE_START_U = %.4f" % start_u)
    lines.append("REFERENCE_LINE_START_X = %.4f" % start_x)
    lines.append("REFERENCE_LINE_START_Y = %.4f" % start_y)
    lines.append("REFERENCE_LINE_START_PHI = %.6f" % start_phi)
    lines.append("REFERENCE_LINE_END_U = %.4f" % end_u)
    lines.append("REFERENCE_LINE_END_X = %.4f" % end_x)
    lines.append("REFERENCE_LINE_END_Y = %.4f" % end_y)
    lines.append("REFERENCE_LINE_END_PHI = %.6f" % end_phi)
    lines.append("REFERENCE_LINE_INCREMENT = %.4f" % u_increment)
    lines.append("LONG_SECTION_V_RIGHT = %.4f" % v_right)
    lines.append("LONG_SECTION_V_LEFT = %.4f" % v_left)
    lines.append("LONG_SECTION_V_INCREMENT = %.4f" % v_increment)
    lines.append("$")
    lines.append("$KD_Definition")
    lines.append(CRG_FORMAT_ASCII)
    if curved:
        lines.append("D:reference line phi,rad")
    for v in v_values:
        lines.append("D:long section at v = %.3f,m" % v)
    lines.append("$")
    lines.append("$" * 80)
    for (u, x, y, phi), row in zip(u_samples, rows):
        fields = ([_fmt(phi)] if curved else []) + [_fmt(z) for z in row]
        for i in range(0, len(fields), FIELDS_PER_LINE):
            lines.append("".join(fields[i:i + FIELDS_PER_LINE]))
    os.makedirs(os.path.dirname(os.path.abspath(filepath)) or ".", exist_ok=True)
    with open(filepath, "w", encoding="ascii", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return {"path": filepath, "u_samples": len(u_samples), "v_samples": len(v_values),
            "length_m": end_u - start_u, "width_m": v_left - v_right, "curved": curved,
            "misses": misses, "bytes": os.path.getsize(filepath)}


# --------------------------------------------------------------------------- #
# Reader (round-trip checks, import)                                            #
# --------------------------------------------------------------------------- #

def read_crg(filepath):
    """Parse an ASCII OpenCRG file -> {'header': {...}, 'columns': [...],
    'records': [[...], ...]} (values as float, blanks as None)."""
    header, columns, records = {}, [], []
    fmt = None
    with open(filepath, "r", encoding="ascii", errors="replace") as fh:
        text = fh.read()
    head, sep, data = text.partition("\n" + "$" * 20)
    block = None
    for line in head.splitlines():
        stripped = line.strip()
        if stripped.startswith("$") and len(stripped) > 1 and not stripped.startswith("$$"):
            block = stripped[1:].strip()
            continue
        if stripped == "$":
            block = None
            continue
        if block == "ROAD_CRG" and "=" in stripped:
            k, v = [p.strip() for p in stripped.split("=", 1)]
            try:
                header[k] = float(v)
            except ValueError:
                header[k] = v
        elif block == "KD_Definition":
            if stripped.startswith("#:"):
                fmt = stripped
            elif stripped.startswith("D:"):
                columns.append(stripped[2:])
    if fmt != CRG_FORMAT_ASCII:
        raise ValueError("unsupported data format %r (only %s)" % (fmt, CRG_FORMAT_ASCII))
    ncol = len(columns)
    body = data.split("\n", 1)[1] if data else ""
    values = []
    for line in body.splitlines():
        if not line.strip() and not values:
            continue
        for i in range(0, len(line), FIELD_W):
            field = line[i:i + FIELD_W]
            if len(field) < FIELD_W and not field.strip():
                continue
            values.append(float(field) if field.strip() else None)
    for i in range(0, len(values) - ncol + 1, ncol):
        records.append(values[i:i + ncol])
    return {"header": header, "columns": columns, "records": records, "format": fmt}


# --------------------------------------------------------------------------- #
# Operator                                                                      #
# --------------------------------------------------------------------------- #

def refline_of(obj):
    """The reference line stored on a PCG road object (metres), else None."""
    raw = obj.get("pcg_refline")
    if not raw:
        return None
    pts = json.loads(raw) if isinstance(raw, str) else list(raw)
    return [(p[0], p[1]) for p in pts]


def refline_from_object(obj, resample_m=1.0):
    """A reference line (metres) from any curve / edge-chain / road object."""
    from bl_ui import sysml_pcg_roads
    pts = sysml_pcg_roads.polyline_of_object(obj, resample_m=resample_m)
    return [(p[0], p[1]) for p in pts] if len(pts) >= 2 else None


class OBJECT_OT_pcg_export_crg(bpy.types.Operator):
    """Export the active surface (PCG terrain, OpenDRIVE road or any mesh) as an OpenCRG road-surface file"""
    bl_idname = "object.pcg_export_crg"
    bl_label = "Export OpenCRG"
    bl_options = {'REGISTER'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    filter_glob: bpy.props.StringProperty(default="*.crg", options={'HIDDEN'})
    u_increment: bpy.props.FloatProperty(name="U Increment (m)", default=0.5, min=0.01)
    v_increment: bpy.props.FloatProperty(name="V Increment (m)", default=0.5, min=0.01)
    v_extent: bpy.props.FloatProperty(name="Half Width (m)", default=0.0, min=0.0,
                                      description="Lateral half extent; 0 = the surface's own extent")
    use_refline: bpy.props.BoolProperty(name="Use Road Reference Line", default=True,
                                        description="Follow the road's stored reference line when the object is an OpenDRIVE road")
    refline_object: bpy.props.StringProperty(name="Reference Curve",
                                             description="Curve / edge-chain object to follow instead (e.g. a road you drew)")

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == 'MESH'

    def invoke(self, context, event):
        if not self.filepath:
            self.filepath = bpy.path.ensure_ext(context.active_object.name.replace(" ", "_"), ".crg")
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        obj = context.active_object
        refline = None
        if self.refline_object and self.refline_object in bpy.data.objects:
            refline = refline_from_object(bpy.data.objects[self.refline_object], self.u_increment)
        elif self.use_refline:
            refline = refline_of(obj)
        vl = vr = None
        if self.v_extent > 0:
            vl, vr = self.v_extent, -self.v_extent
        elif refline is not None:
            vl, vr = obj.get("pcg_v_left", 2.0), obj.get("pcg_v_right", -2.0)
        rep = export_crg(obj, bpy.path.abspath(self.filepath), refline, self.u_increment,
                         self.v_increment, vl, vr)
        self.report({'INFO'}, "OpenCRG: %d x %d samples, %.1f m x %.1f m -> %s" % (
            rep["u_samples"], rep["v_samples"], rep["length_m"], rep["width_m"],
            os.path.basename(rep["path"])))
        return {'FINISHED'}


classes = (OBJECT_OT_pcg_export_crg,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
