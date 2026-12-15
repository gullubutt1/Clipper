"""
Reel Studio - satisfying physics builder (runs INSIDE Blender).

    blender -b --factory-startup -P build_physics.py -- --plan plan.json --out OUT_DIR --mode final

Builds one clean studio scene from a recipe (dominoes, plinko, pour, smash, stairs), lets Blender's
rigid-body physics simulate it for real, then:
  * finds when things settle and how long the video should be
  * animates the camera from where the action actually is (e.g. following the falling dominoes)
  * writes impacts.json (when and how hard things hit, and where on screen) for the sound design
  * renders JPEG frames (final/draft) or a few PNG stills (preview)

Progress goes to stdout as one JSON object per line, like the rest of the engine.
"""

import argparse
import json
import math
import os
import random
import sys
import time

import bpy  # bpy first: in the standalone bpy module, bmesh only exists after it
import bmesh
from mathutils import Euler, Matrix, Vector
from bpy_extras.object_utils import world_to_camera_view

FPS = 30


def emit(kind, **data):
    data["type"] = kind
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def progress(step, pct=None, message=""):
    emit("progress", step=step, pct=None if pct is None else round(max(0, min(100, pct)), 1), message=message)


def warn(msg):
    sys.stderr.write("[physics] " + str(msg) + "\n")
    sys.stderr.flush()


# ----------------------------------------------------------------- look

PALETTES = {   # backdrop, floor-ish accent, object colours (a gradient runs through them)
    "candy": ("#f6e9ef", ["#ff8fab", "#ffc2d1", "#ffd6a5", "#fdffb6", "#caffbf", "#9bf6ff", "#a0c4ff", "#bdb2ff"]),
    "rainbow": ("#f2f0eb", ["#ff595e", "#ff924c", "#ffca3a", "#8ac926", "#1982c4", "#4267ac", "#6a4c93"]),
    "ocean": ("#e8f1f5", ["#03045e", "#0077b6", "#00b4d8", "#90e0ef", "#caf0f8"]),
    "sunset": ("#fbeee6", ["#ffbe0b", "#fb5607", "#ff006e", "#8338ec", "#3a86ff"]),
    "mint": ("#eef6f1", ["#2d6a4f", "#40916c", "#52b788", "#74c69d", "#b7e4c7", "#d8f3dc"]),
    "noir": ("#26262b", ["#f8f9fa", "#dee2e6", "#adb5bd", "#e9c46a", "#f4a261"]),
    "gold": ("#222228", ["#b8860b", "#d4a017", "#f1c232", "#ffe08a", "#fff3c4"]),
    "neon": ("#1c1a26", ["#ff00e5", "#7b2ff7", "#00e0ff", "#00ffa3", "#faff00"]),
}
DARK = {"noir", "gold", "neon"}


def hex_rgb(value):
    v = str(value).lstrip("#")
    try:
        rgb = [int(v[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    except ValueError:
        rgb = [0.5, 0.5, 0.5]
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)


def gradient(colors, t):
    t = max(0.0, min(1.0, t)) * (len(colors) - 1)
    i = min(int(t), len(colors) - 2)
    a, b = hex_rgb(colors[i]), hex_rgb(colors[i + 1])
    u = t - i
    return tuple(a[k] * (1 - u) + b[k] * u for k in range(3))


def node_material(name, rough=0.32, metal=0.0, coat=0.0, color=None, emission=0.0):
    """One material for many objects: the colour comes from each object's own colour (Object Info)."""
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(n)
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None) or nt.nodes.new("ShaderNodeOutputMaterial")
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], out.inputs[0])
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    for nm in ("Coat Weight", "Clearcoat"):
        if nm in b.inputs:
            b.inputs[nm].default_value = coat
            break
    if color is None:
        info = nt.nodes.new("ShaderNodeObjectInfo")
        nt.links.new(info.outputs["Color"], b.inputs["Base Color"])
        if emission:
            for nm in ("Emission Color", "Emission"):
                if nm in b.inputs:
                    nt.links.new(info.outputs["Color"], b.inputs[nm])
                    break
            if "Emission Strength" in b.inputs:
                b.inputs["Emission Strength"].default_value = emission
    else:
        b.inputs["Base Color"].default_value = (*color, 1.0)
    return m


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


def new_mesh_obj(name, bm, mat=None, smooth=False):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    if smooth:
        for p in me.polygons:
            p.use_smooth = True
    o = bpy.data.objects.new(name, me)
    if mat:
        o.data.materials.append(mat)
    return link(o)


def box_mesh(name, size, bevel=0.0):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co = Vector((v.co.x * size[0], v.co.y * size[1], v.co.z * size[2]))
    if bevel > 0:
        bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel, segments=2, affect="EDGES")
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    return me


def sphere_mesh(name, r, seg=24):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=seg, v_segments=seg // 2, radius=r)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    return me


def cyl_mesh(name, r, depth, seg=24, axis="Z"):
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=seg, radius1=r, radius2=r, depth=depth)
    if axis == "Y":
        bmesh.ops.rotate(bm, verts=bm.verts, cent=(0, 0, 0), matrix=Matrix.Rotation(math.pi / 2, 3, "X"))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        if abs(p.normal.z if axis == "Z" else p.normal.y) < 0.5:
            p.use_smooth = True
    return me


def obj_from(name, me, mat, loc, rot=(0, 0, 0)):
    o = bpy.data.objects.new(name, me)
    if mat and not me.materials:
        me.materials.append(mat)
    o.location = loc
    o.rotation_euler = rot
    return link(o)


# ----------------------------------------------------------------- physics helpers

DYNAMIC = []     # (obj, kind, top_offset) for impacts and settling
PASSIVE = []


def add_bodies(objs, kind="ACTIVE", shape="BOX", mass=1.0, friction=0.5, bounce=0.1, margin=None,
               damping=(0.04, 0.1), sleep=False):
    if not objs:
        return
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    bpy.ops.rigidbody.objects_add(type=kind)
    for o in objs:
        rb = o.rigid_body
        rb.collision_shape = shape
        rb.mass = mass
        rb.friction = friction
        rb.restitution = bounce
        rb.linear_damping, rb.angular_damping = damping
        if margin is not None:
            rb.use_margin = True
            rb.collision_margin = margin
        if kind == "ACTIVE":
            rb.use_deactivation = sleep
            if sleep:
                rb.use_start_deactivated = False
                rb.deactivate_linear_velocity = 0.12
                rb.deactivate_angular_velocity = 0.25
    bpy.ops.object.select_all(action="DESELECT")


def ground(size=200):
    me = box_mesh("ground", (size, size, 1.0))
    g = obj_from("ground_collider", me, None, (0, 0, -0.5))
    g.hide_render = True
    g.display_type = "WIRE"
    add_bodies([g], "PASSIVE", "BOX", friction=0.6, bounce=0.2)
    return g


def emitter_keys(o, home, spawn, f, vel=(0, 0, -3.0)):
    """Keep a body parked (kinematic) at `home`; just before frame f it appears above `spawn` and moves
    down at `vel` m/s for two frames, then it is let go at f keeping that speed. Moving in already
    means bodies released one after another never start inside each other."""
    rb = o.rigid_body
    v = Vector(vel) / FPS
    rb.kinematic = True
    o.location = home
    o.keyframe_insert("location", frame=1)
    rb.keyframe_insert("kinematic", frame=1)
    if f - 3 > 1:
        o.keyframe_insert("location", frame=f - 3)
    for back in (2, 1, 0):
        o.location = Vector(spawn) - v * back
        o.keyframe_insert("location", frame=f - back)
    rb.keyframe_insert("kinematic", frame=f - 1)
    rb.kinematic = False
    rb.keyframe_insert("kinematic", frame=f)
    act = o.animation_data.action if o.animation_data else None
    if act:
        for fc in fcurves(act):
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR" if fc.data_path == "location" else "CONSTANT"
            if fc.data_path == "location":   # parked -> spawn must jump, not glide
                pts = fc.keyframe_points
                if len(pts) >= 2:
                    pts[len(pts) - 4 if len(pts) >= 4 else 0].interpolation = "CONSTANT"


def fcurves(action):
    out = list(getattr(action, "fcurves", []) or [])
    for layer in getattr(action, "layers", []) or []:
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", []) or []:
                out.extend(bag.fcurves)
    return out


def parking(i):
    """Far-away parking spot for bodies waiting to be released (out of view, never touching)."""
    return Vector((300 + (i % 40) * 3, 300 + (i // 40) * 3, 50))


# ----------------------------------------------------------------- studio

def studio(pal_name, rng, focus_size=6.0):
    bg, colors = PALETTES.get(pal_name, PALETTES["candy"])
    dark = pal_name in DARK
    scene = bpy.context.scene
    # curved backdrop ("cyclorama"): floor that bends up into a wall far behind
    bm = bmesh.new()
    prof = []
    for y in (-60, -10, 10, 24):
        prof.append((y, 0.0))
    R = 14
    for k in range(1, 13):
        a = k / 12 * math.pi / 2
        prof.append((24 + R * math.sin(a), R - R * math.cos(a)))
    prof.append((24 + R, 60))
    xs = (-80, 80)
    rows = []
    for (y, z) in prof:
        rows.append([bm.verts.new((x, y, z)) for x in xs])
    for i in range(len(rows) - 1):
        bm.faces.new((rows[i][0], rows[i][1], rows[i + 1][1], rows[i + 1][0]))
    m = node_material("backdrop", rough=0.95,
                      color=tuple(c * (0.78 if not dark else 1.0) for c in hex_rgb(bg)))
    cyc = new_mesh_obj("backdrop", bm, m, smooth=True)
    # lights: soft key, fill, rim
    def area(name, loc, energy, size, color=(1, 1, 1)):
        d = bpy.data.lights.new(name, "AREA")
        d.energy = energy
        d.size = size
        d.color = color
        o = bpy.data.objects.new(name, d)
        o.location = loc
        link(o)
        look_at(o, Vector((0, 0, 0)))
        return o
    k = focus_size / 6
    boost = 1.6 if dark else 1.0
    area("key", (-6 * k, -8 * k, 10 * k), 2000 * k * k * boost, 7 * k, (1.0, 0.97, 0.92))
    area("fill", (9 * k, -6 * k, 4 * k), 700 * k * k * boost, 9 * k, (0.92, 0.95, 1.0))
    area("rim", (2 * k, 10 * k, 7 * k), 1500 * k * k * (1.4 if dark else 1.0), 5 * k, (1, 1, 1))
    w = bpy.data.worlds.new("world")
    scene.world = w
    w.use_nodes = True
    bgn = next((n for n in w.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bgn is None:
        bgn = w.node_tree.nodes.new("ShaderNodeBackground")
        out = next((n for n in w.node_tree.nodes if n.type == "OUTPUT_WORLD"), None) \
            or w.node_tree.nodes.new("ShaderNodeOutputWorld")
        w.node_tree.links.new(bgn.outputs[0], out.inputs[0])
    bgn.inputs[0].default_value = (*hex_rgb(bg), 1.0)
    bgn.inputs[1].default_value = 0.35 if not dark else 0.12
    return colors, dark


def look_at(obj, target):
    d = Vector(target) - obj.location
    obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def configure_render(scene, mode, plan):
    for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            scene.render.engine = eng
            break
        except TypeError:
            continue
    r = scene.render
    r.resolution_x, r.resolution_y = 1080, 1920
    r.resolution_percentage = {"preview": 40, "draft": 50}.get(mode, 100)
    if plan.get("resolution_percent"):
        r.resolution_percentage = int(plan["resolution_percent"])
    r.fps = FPS
    samples = {"preview": 12, "draft": 24}.get(mode, 48)
    if plan.get("samples_override"):
        samples = int(plan["samples_override"])
    try:
        scene.eevee.taa_render_samples = samples
    except Exception:
        pass
    for attr, val in (("use_raytracing", mode != "preview"), ("use_gtao", True), ("use_shadows", True)):
        try:
            setattr(scene.eevee, attr, val)
        except Exception:
            pass
    try:
        scene.view_settings.view_transform = "AgX"
        for look in ("AgX - Medium High Contrast", "Medium High Contrast", "AgX - Punchy", "Punchy"):
            try:
                scene.view_settings.look = look
                break
            except TypeError:
                continue
    except Exception:
        pass
    if mode != "preview":
        try:
            r.use_motion_blur = True
            r.motion_blur_shutter = 0.4
        except Exception:
            pass
    s = r.image_settings
    s.file_format = "PNG" if mode == "preview" else "JPEG"
    if mode != "preview":
        try:
            s.quality = 95
        except Exception:
            pass
    try:
        s.color_mode = "RGB"
    except Exception:
        pass
    setup_glow(scene, 0.25)


def setup_glow(scene, strength):
    try:
        ng = bpy.data.node_groups.new("Glow", "CompositorNodeTree")
        rl = ng.nodes.new("CompositorNodeRLayers")
        gl = ng.nodes.new("CompositorNodeGlare")
        for v in ("Bloom", "BLOOM", "Fog Glow", "FOG_GLOW"):
            try:
                gl.inputs["Type"].default_value = v
                break
            except Exception:
                continue
        for name, val in (("Threshold", 0.95), ("Strength", strength), ("Size", 0.5)):
            try:
                gl.inputs[name].default_value = val
            except Exception:
                pass
        out = ng.nodes.new("NodeGroupOutput")
        ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        ng.links.new(rl.outputs["Image"], gl.inputs["Image"])
        ng.links.new(gl.outputs[0], out.inputs[0])
        scene.compositing_node_group = ng
    except Exception as e:
        warn(f"Glow skipped: {e}")


# ----------------------------------------------------------------- recipes

def tint(objs, colors, rng, mode="order"):
    n = max(1, len(objs) - 1)
    for i, o in enumerate(objs):
        t = i / n if mode == "order" else rng.random()
        o.color = (*gradient(colors, t), 1.0)


# ---- dominoes

def path_points(shape, count, spacing, rng):
    """Returns a list of branches; each branch is a list of (x, y, heading) along which dominoes stand."""
    def resample(poly, step):
        out, carry = [], 0.0
        for i in range(len(poly) - 1):
            a, b = Vector(poly[i]), Vector(poly[i + 1])
            seg = (b - a).length
            if seg < 1e-6:
                continue
            d = carry
            while d < seg:
                p = a + (b - a) * (d / seg)
                h = math.atan2(b.y - a.y, b.x - a.x)
                out.append((p.x, p.y, h))
                d += step
            carry = d - seg
        return out

    if shape == "spiral":
        gap = 1.45
        b = gap / (2 * math.pi)
        r, th, poly = 3.2, 0.0, []
        length, target = 0.0, count * spacing
        while length < target + 2:
            poly.append((r * math.cos(th), r * math.sin(th)))
            dth = 0.05 / max(r, 0.5)
            th += dth
            r += b * dth
            length += math.hypot(r, b) * dth
        branches = [resample(poly[::-1], spacing)]    # outside in: ends in the middle
    elif shape == "heart":
        pts = []
        for k in range(2001):
            t = k / 2000 * 2 * math.pi
            x = 16 * math.sin(t) ** 3
            y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
            pts.append((x, y))
        per = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        s = count * spacing / per
        pts = [(x * s, y * s) for x, y in pts]
        half = len(pts) // 2
        left = pts[:half + 1]
        right = pts[half:][::-1]
        # both sides start at the top dip and meet at the bottom tip
        top = min(range(len(pts)), key=lambda i: abs(pts[i][0]) + (0 if pts[i][1] > 0 else 99))
        branches = [resample(left[2:-6], spacing), resample(right[2:-6], spacing)]
    elif shape == "wave":
        L = count * spacing * 0.86
        amp = rng.uniform(1.6, 2.6)
        wl = rng.uniform(7, 10)
        poly = [(-L / 2 + L * k / 1500, amp * math.sin(2 * math.pi * (L * k / 1500) / wl)) for k in range(1501)]
        branches = [resample(poly, spacing)]
    else:   # snake
        rowlen = rng.choice([10, 12, 14])
        gapr = 1.6
        poly, y, d = [], 0.0, 1
        length = 0.0
        while length < count * spacing + 2:
            xa, xb = (-rowlen / 2, rowlen / 2) if d > 0 else (rowlen / 2, -rowlen / 2)
            poly.extend([(xa, y), (xb, y)])
            length += rowlen
            cx = xb
            for k in range(1, 24):
                a = k / 24 * math.pi
                poly.append((cx + d * gapr * math.sin(a), y + gapr - gapr * math.cos(a)))
            length += math.pi * gapr
            y += 2 * gapr
            d = -d
        branches = [resample(poly, spacing)]
    total = sum(len(b) for b in branches)
    if total > count:   # trim evenly
        k = count / total
        branches = [b[:max(2, int(len(b) * k))] for b in branches]
    return branches


def recipe_dominoes(p, colors, rng):
    H, W, T = 1.0, 0.5, 0.13
    spacing = 0.58
    branches = path_points(p.get("variant", "spiral"), int(p.get("count", 220)), spacing, rng)
    me = box_mesh("domino", (T, W, H), bevel=0.012)
    mat = node_material("dominoes", rough=0.28, coat=0.6)
    me.materials.append(mat)
    allobjs, chains = [], []
    k = 0
    for bi, br in enumerate(branches):
        chain = []
        for i, (x, y, h) in enumerate(br):
            o = obj_from(f"d{k:04d}", me, None, (x, y, H / 2), (0, 0, h))
            chain.append(o)
            allobjs.append(o)
            k += 1
        chains.append(chain)
    tint(allobjs, colors, rng)
    add_bodies(allobjs, "ACTIVE", "BOX", mass=0.3, friction=0.45, bounce=0.05, margin=0.002, damping=(0.02, 0.05))
    for chain in chains:   # tip the first one
        if chain:
            o = chain[0]
            o.rotation_euler = Euler((0, math.radians(22), o.rotation_euler.z), "XYZ")
            hx = math.cos(o.rotation_euler.z), math.sin(o.rotation_euler.z)
            o.location.x += hx[0] * 0.18
            o.location.y += hx[1] * 0.18
            o.location.z = H / 2 - 0.05
    for o in allobjs:
        DYNAMIC.append((o, "wood", Vector((0, 0, H / 2))))
    return {"chains": chains, "size": H, "kind": "dominoes"}


# ---- plinko (Galton board)

def recipe_plinko(p, colors, rng):
    n = int(p.get("count", 220))
    rows = int(p.get("rows", 13))
    dx = 0.25
    ball_r = 0.072
    cols = 11
    width = cols * dx
    pegs_h = rows * dx * 0.87
    bins_h = float(p.get("bins", 2.1))
    peg_top = bins_h + 0.3 + pegs_h
    depth = 0.17
    board = node_material("board", rough=0.5, color=hex_rgb("#ffffff") if p.get("palette") not in DARK else hex_rgb("#26262c"))
    pegm = node_material("pegs", rough=0.2, metal=0.9, color=(0.9, 0.9, 0.92))
    parts = []
    # back plate (visible) and invisible front glass
    back = obj_from("back", box_mesh("back", (width + 0.5, 0.06, peg_top + 1.7), 0.01), board, (0, depth / 2 + 0.03, (peg_top + 1.7) / 2))
    front = obj_from("front", box_mesh("front", (width + 0.5, 0.06, peg_top + 1.7)), None, (0, -depth / 2 - 0.03, (peg_top + 1.7) / 2))
    front.hide_render = True
    parts += [back, front]
    # side walls
    for sx in (-1, 1):
        parts.append(obj_from(f"side{sx}", box_mesh(f"side{sx}", (0.08, depth + 0.12, peg_top + 1.7), 0.01), board,
                              (sx * (width / 2 + 0.04), 0, (peg_top + 1.7) / 2)))
    # funnel at the top
    ang = math.radians(22)
    plen = (width / 2 - 0.12) / math.cos(ang)
    for sx in (-1, 1):
        cx = sx * (0.12 + plen / 2 * math.cos(ang))
        cz = peg_top + 0.42 + plen / 2 * math.sin(ang)
        f = obj_from(f"funnel{sx}", box_mesh(f"funnel{sx}", (plen, depth, 0.05), 0.01), board,
                     (cx, 0, cz), (0, -sx * ang, 0))
        parts.append(f)
    # pegs (cylinder along Z, stood on their side: Bullet's cylinder shape is always along local Z)
    pm = cyl_mesh("peg", 0.028, depth, 16)
    pm.materials.append(pegm)
    for r in range(rows):
        z = peg_top - r * dx * 0.87
        off = (r % 2) * dx / 2
        for c in range(-cols, cols + 1):
            x = c * dx + off - dx / 4
            if abs(x) < width / 2 - 0.06:
                parts.append(obj_from(f"peg{r}_{c}", pm, None, (x, 0, z), (math.pi / 2, 0, 0)))
    # bins
    dm = box_mesh("div", (0.03, depth, bins_h), 0.008)
    dm.materials.append(pegm)
    k = int((width / 2) // (dx))
    for c in range(-k, k + 1):
        parts.append(obj_from(f"div{c}", dm, None, (c * dx - dx / 4 + dx / 2, 0, bins_h / 2)))
    base = obj_from("base", box_mesh("base", (width + 0.5, depth + 0.12, 0.1), 0.01), board, (0, 0, -0.05))
    parts.append(base)
    add_bodies(parts, "PASSIVE", "MESH", friction=0.2, bounce=0.35, margin=0.002)
    for o in parts:
        if o.name.startswith(("peg", "div")):
            o.rigid_body.collision_shape = "CYLINDER" if o.name.startswith("peg") else "BOX"
    # balls, released one by one from the top
    bm = sphere_mesh("ball", ball_r, 20)
    mat = node_material("balls", rough=0.18, coat=0.8)
    bm.materials.append(mat)
    balls = [obj_from(f"b{i:04d}", bm, None, parking(i)) for i in range(n)]
    tint(balls, colors, rng)
    add_bodies(balls, "ACTIVE", "SPHERE", mass=0.05, friction=0.15, bounce=0.35, damping=(0.0, 0.05), sleep=True)
    rate = int(p.get("every", 3))
    for i, o in enumerate(balls):
        f = 20 + i * rate
        spawn = Vector((rng.uniform(-0.04, 0.04), 0, peg_top + 1.25))
        emitter_keys(o, parking(i), spawn, f, (0, 0, -2.2))
        DYNAMIC.append((o, "marble", Vector((0, 0, 0))))
    return {"kind": "plinko", "release_end": 20 + n * rate, "bounds": (width + 0.6, peg_top + 1.8),
            "centre": Vector((0, 0, (peg_top + 1.7) / 2))}


# ---- pour into a bowl

def lathe_mesh(name, profile, seg=48):
    bm = bmesh.new()
    rings = []
    for (r, z) in profile:
        ring = [bm.verts.new((r * math.cos(2 * math.pi * k / seg), r * math.sin(2 * math.pi * k / seg), z))
                for k in range(seg)]
        rings.append(ring)
    for i in range(len(rings) - 1):
        for k in range(seg):
            bm.faces.new((rings[i][k], rings[i][(k + 1) % seg], rings[i + 1][(k + 1) % seg], rings[i + 1][k]))
    bm.faces.new(rings[0])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    return me


def recipe_pour(p, colors, rng):
    n = int(p.get("count", 420))
    r = 0.085
    shape = p.get("variant", "bowl")
    if shape == "glass":
        prof = [(0.0, 0.0), (0.75, 0.0), (0.8, 0.05), (0.85, 1.8), (0.95, 1.82), (0.9, 1.8), (0.8, 0.12), (0.0, 0.12)]
        top = 1.8
    else:
        prof = [(0.0, 0.0), (0.55, 0.0), (0.62, 0.05)] + \
               [(0.62 + 0.75 * math.sin(a), 0.05 + 0.85 * (1 - math.cos(a))) for a in [k / 10 * math.pi / 2 for k in range(1, 11)]] + \
               [(1.42, 0.92), (1.33, 0.9)] + \
               [(0.55 + 0.75 * math.sin(a), 0.14 + 0.78 * (1 - math.cos(a))) for a in [k / 10 * math.pi / 2 for k in range(10, 0, -1)]] + \
               [(0.0, 0.14)]
        top = 0.92
    me = lathe_mesh("bowl", prof)
    pal_dark = p.get("palette") in DARK
    bowl = obj_from("bowl", me, node_material("bowl", rough=0.15, coat=1.0,
                                             color=hex_rgb("#f5f3ef" if not pal_dark else "#2a2a30")), (0, 0, 0))
    add_bodies([bowl], "PASSIVE", "MESH", friction=0.3, bounce=0.2, margin=0.004)
    bm_ = sphere_mesh("marble", r, 20)
    bm_.materials.append(node_material("marbles", rough=0.12, coat=1.0))
    balls = [obj_from(f"m{i:04d}", bm_, None, parking(i)) for i in range(n)]
    tint(balls, colors, rng, "order" if p.get("order", True) else "random")
    add_bodies(balls, "ACTIVE", "SPHERE", mass=0.04, friction=0.25, bounce=0.3, damping=(0.02, 0.1), sleep=True)
    per = int(p.get("per_frame", 2))
    spout = Vector((0.12, 0.0, top + 2.4))
    slots = [Vector((0, 0, 0))] + [Vector((0.19 * math.cos(a), 0.19 * math.sin(a), 0))
                                   for a in [k * 2 * math.pi / 6 for k in range(6)]]
    order = list(range(len(slots)))
    for i, o in enumerate(balls):
        f = 15 + i // per
        slot = slots[order[i % len(slots)]]
        if i % len(slots) == len(slots) - 1:
            rng.shuffle(order)
        jitter = Vector((rng.uniform(-0.015, 0.015), rng.uniform(-0.015, 0.015), 0))
        emitter_keys(o, parking(i), spout + slot + jitter, f, (0, 0, -5.5))
        DYNAMIC.append((o, "marble", Vector((0, 0, 0))))
    return {"kind": "pour", "release_end": 15 + n // per, "centre": Vector((0, 0, top * 0.6)), "top": top}


# ---- smash: wrecking ball into a tower / wall / pyramid

def recipe_smash(p, colors, rng):
    target = p.get("variant", "tower")
    blocks = []
    if target == "tower":
        bx, by, bz = 0.42, 1.26, 0.25
        me = box_mesh("block", (bx, by, bz), 0.015)
        layers = int(p.get("count", 18))
        for L in range(layers):
            for k in (-1, 0, 1):
                if L % 2 == 0:
                    loc, rot = (k * (bx + 0.003), 0, bz / 2 + L * bz), (0, 0, 0)
                else:
                    loc, rot = (0, k * (bx + 0.003), bz / 2 + L * bz), (0, 0, math.pi / 2)
                blocks.append(obj_from(f"k{L}_{k}", me, None, loc, rot))
        height = layers * bz
        hit_z = height * 0.45
    elif target == "wall":
        bx, by, bz = 0.8, 0.4, 0.38
        me = box_mesh("brick", (bx, by, bz), 0.02)
        cols, rows = int(p.get("cols", 11)), int(p.get("count", 11))
        for r_ in range(rows):
            off = (r_ % 2) * bx / 2
            for c in range(cols + (r_ % 2)):
                x = (c - cols / 2) * (bx + 0.004) + bx / 2 - off
                if abs(x) > cols * bx / 2 + 0.01:
                    continue
                blocks.append(obj_from(f"w{r_}_{c}", me, None, (x, 0, bz / 2 + r_ * (bz + 0.002))))
        height = rows * bz
        hit_z = height * 0.5
    else:   # pyramid
        s = 0.42
        me = box_mesh("cube", (s, s, s), 0.02)
        base = int(p.get("count", 7))
        for L in range(base):
            n_ = base - L
            for i in range(n_):
                for j in range(n_):
                    loc = ((i - (n_ - 1) / 2) * (s + 0.004), (j - (n_ - 1) / 2) * (s + 0.004), s / 2 + L * (s + 0.001))
                    blocks.append(obj_from(f"p{L}_{i}_{j}", me, None, loc))
        height = base * s
        hit_z = height * 0.35
    me.materials.append(node_material("blocks", rough=0.35, coat=0.4))
    # colour by height so the collapse mixes the gradient
    blocks.sort(key=lambda o: (o.location.z, o.location.x))
    tint(blocks, colors, rng)
    add_bodies(blocks, "ACTIVE", "BOX", mass=0.6, friction=0.6, bounce=0.05, margin=0.002, damping=(0.04, 0.12))
    for b in blocks:
        DYNAMIC.append((b, "stone" if target == "wall" else "wood", Vector((0, 0, 0))))
    # wrecking ball on a chain from a pivot above
    R = 0.62 if target != "pyramid" else 0.5
    L = max(4.5, hit_z + 4.0)
    pivot = Vector((0, -0.2 - R * 0.2, hit_z + L))
    ang = math.radians(float(p.get("swing", 62)))
    ball_loc = pivot + Vector((0, -L * math.sin(ang), -L * math.cos(ang)))
    ballm = node_material("wrecking", rough=0.25, metal=0.9, color=(0.06, 0.06, 0.07))
    ball = obj_from("wrecking_ball", sphere_mesh("wball", R, 32), ballm, ball_loc)
    anchor = obj_from("anchor", box_mesh("anchor", (0.2, 0.2, 0.2)), None, pivot)
    anchor.hide_render = True
    add_bodies([anchor], "PASSIVE", "BOX")
    add_bodies([ball], "ACTIVE", "SPHERE", mass=60.0, friction=0.4, bounce=0.1, damping=(0.0, 0.05))
    DYNAMIC.append((ball, "heavy", Vector((0, 0, 0))))
    c = bpy.data.objects.new("hinge", None)
    link(c)
    c.location = pivot
    bpy.context.view_layer.objects.active = c
    c.select_set(True)
    bpy.ops.rigidbody.constraint_add(type="POINT")
    c.rigid_body_constraint.object1 = anchor
    c.rigid_body_constraint.object2 = ball
    # chain: a thin cylinder from the pivot that stretches to the ball (Stretch To aims local +Y)
    cm = cyl_mesh("chain", 0.035, 1.0, 12, axis="Y")
    cm.transform(Matrix.Translation((0, 0.5, 0)))
    chain = obj_from("chain", cm, node_material("chainm", 0.3, 0.9, color=(0.2, 0.2, 0.22)), pivot)
    cn = chain.constraints.new("STRETCH_TO")
    cn.target = ball
    cn.rest_length = 1.0
    cn.volume = "NO_VOLUME"
    return {"kind": "smash", "ball": ball, "blocks": blocks, "height": height, "hit_z": hit_z,
            "centre": Vector((0, 0, height * 0.45))}


# ---- stairs

def recipe_stairs(p, colors, rng):
    steps = int(p.get("steps", 12))
    rise, run, width = 0.34, 0.5, 3.0
    sm = node_material("stairs", rough=0.5, color=hex_rgb("#ffffff" if p.get("palette") not in DARK else "#55555f"))
    parts = []
    for i in range(steps):
        h = (steps - i) * rise
        parts.append(obj_from(f"step{i}", box_mesh(f"step{i}", (run, width, h), 0.01), sm,
                              (i * run, 0, h / 2)))
    # side rails keep things on the stairs
    rail = node_material("rail", 0.25, 0.8, color=(0.85, 0.85, 0.88))
    for sy in (-1, 1):
        rh = steps * rise + 1.5
        r_ = obj_from(f"rail{sy}", box_mesh(f"rail{sy}", (steps * run + 2, 0.06, rh)), rail,
                      ((steps * run) / 2 - 0.4, sy * (width / 2 + 0.03), rh / 2))
        r_.hide_render = True
        parts.append(r_)
    add_bodies(parts, "PASSIVE", "BOX", friction=0.5, bounce=0.35)
    n = int(p.get("count", 70))
    meshes = [sphere_mesh("s", 0.16, 20), box_mesh("c", (0.28, 0.28, 0.28), 0.03), cyl_mesh("cy", 0.15, 0.3, 20)]
    mat = node_material("toys", rough=0.25, coat=0.7)
    for m in meshes:
        m.materials.append(mat)
    objs, shapes = [], []
    mix = p.get("variant", "mixed")
    for i in range(n):
        k = 0 if mix == "balls" else (1 if mix == "cubes" else i % 3)
        o = obj_from(f"t{i:03d}", meshes[k], None, parking(i))
        objs.append(o)
        shapes.append(("SPHERE", "BOX", "CYLINDER")[k])
    tint(objs, colors, rng)
    for shape in ("SPHERE", "BOX", "CYLINDER"):
        group = [o for o, s in zip(objs, shapes) if s == shape]
        add_bodies(group, "ACTIVE", shape, mass=0.4, friction=0.3, bounce=0.55, damping=(0.0, 0.02), sleep=True)
    top = steps * rise
    for i, o in enumerate(objs):
        f = 15 + i * int(p.get("every", 5))
        spawn = Vector((-0.6, rng.uniform(-width / 2 + 0.4, width / 2 - 0.4), top + 0.6 + rng.uniform(0, 0.3)))
        emitter_keys(o, parking(i), spawn, f, (2.8, 0, -1.0))
        o.rotation_euler = (rng.random() * 3, rng.random() * 3, rng.random() * 3)
        DYNAMIC.append((o, "plastic", Vector((0, 0, 0))))
    return {"kind": "stairs", "release_end": 15 + n * int(p.get("every", 5)), "steps": steps, "run": run,
            "rise": rise, "centre": Vector((steps * run / 2, 0, top / 2))}


RECIPES = {"dominoes": recipe_dominoes, "plinko": recipe_plinko, "pour": recipe_pour, "smash": recipe_smash,
           "stairs": recipe_stairs}


# ----------------------------------------------------------------- bake + analyse

def bake(scene, frames):
    rw = scene.rigidbody_world
    rw.point_cache.frame_start = 1
    rw.point_cache.frame_end = frames
    with bpy.context.temp_override(scene=scene, point_cache=rw.point_cache):
        bpy.ops.ptcache.free_bake_all()
        bpy.ops.ptcache.bake(bake=True)


def sample(scene, frames, report=None):
    """Positions (centre and top point) and tilt of every dynamic body, every frame."""
    pos, top, tilt = [], [], []
    for f in range(1, frames + 1):
        scene.frame_set(f)
        pf, tf, af = [], [], []
        for (o, _k, off) in DYNAMIC:
            m = o.matrix_world
            pf.append(m.translation.copy())
            tf.append(m @ off)
            z = m.to_3x3() @ Vector((0, 0, 1))
            af.append(math.degrees(math.acos(max(-1, min(1, z.z)))))
        pos.append(pf)
        top.append(tf)
        tilt.append(af)
        if report and f % 30 == 0:
            report(f / frames)
    return pos, top, tilt


def parked(p):
    return p.x > 250 and p.y > 250


def speeds(pos, f):
    """Speed (m/s) of each body between frame f-1 and f (index f is 0-based)."""
    if f == 0:
        return [0.0] * len(pos[0])
    return [0.0 if parked(a) or parked(b) else (b - a).length * FPS for a, b in zip(pos[f - 1], pos[f])]


def settle_frame(pos, after, still=0.12, hold=24):
    """First frame after `after` from which nothing moves faster than `still` m/s for `hold` frames."""
    quiet = 0
    for f in range(max(1, after), len(pos)):
        mx = max(speeds(pos, f) or [0])
        quiet = quiet + 1 if mx < still else 0
        if quiet >= hold:
            return f - hold
    return len(pos) - 1


def smooth_track(points, alpha=0.08):
    """Forward-backward exponential smoothing of a list of Vectors (no lag, no jitter)."""
    out = [p.copy() for p in points]
    for i in range(1, len(out)):
        out[i] = out[i - 1].lerp(out[i], alpha)
    for i in range(len(out) - 2, -1, -1):
        out[i] = out[i + 1].lerp(out[i], alpha)
    return out


# ----------------------------------------------------------------- camera

def make_camera(lens=35):
    cd = bpy.data.cameras.new("cam")
    cd.lens = lens
    cd.sensor_fit = "VERTICAL"
    cd.sensor_height = 36
    cd.clip_end = 400
    cam = bpy.data.objects.new("cam", cd)
    link(cam)
    tgt = bpy.data.objects.new("cam_target", None)
    link(tgt)
    tc = cam.constraints.new("TRACK_TO")
    tc.target = tgt
    tc.track_axis = "TRACK_NEGATIVE_Z"
    tc.up_axis = "UP_Y"
    cd.dof.use_dof = True
    cd.dof.focus_object = tgt
    cd.dof.aperture_fstop = 4.0
    bpy.context.scene.camera = cam
    return cam, tgt


def key_cam(cam, tgt, f, c, t):
    cam.location = c
    tgt.location = t
    cam.keyframe_insert("location", frame=f)
    tgt.keyframe_insert("location", frame=f)


def fit_distance(cam, w, h):
    """Distance at which a w x h (metres) area fills the vertical frame."""
    lens = cam.data.lens
    vfov = 2 * math.atan(18 / lens)
    hfov = 2 * math.atan(18 * 9 / 16 / lens)
    return max(h / 2 / math.tan(vfov / 2), w / 2 / math.tan(hfov / 2))


def smoothstep(u):
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (u * 6 - 15) + 10)


def camera_dominoes(info, pos, tilt, end_fall, total, rng):
    cam, tgt = make_camera(32)
    cam.data.dof.aperture_fstop = 2.8
    chains = info["chains"]
    flat = [o for ch in chains for o in ch]
    index = {o.name: i for i, (o, _k, _off) in enumerate(DYNAMIC)}
    # the falling front of the chain(s) each frame: mean of the newest fallen domino of each chain
    fronts = []
    for f in range(len(pos)):
        pts = []
        for ch in chains:
            last = 0
            for j, o in enumerate(ch):
                if tilt[f][index[o.name]] > 25:
                    last = j
            pts.append(pos[0][index[ch[min(len(ch) - 1, last + 2)].name]])
        c = Vector((0, 0, 0))
        for p in pts:
            c += p
        fronts.append(c / len(pts))
    fronts = smooth_track(fronts, 0.06)
    xs = [p.x for p in pos[0]]
    ys = [p.y for p in pos[0]]
    centre = Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, 0))
    span = max(max(xs) - min(xs), max(ys) - min(ys)) + 3
    side = rng.choice([-1, 1])
    yaw0 = rng.uniform(0, 2 * math.pi)
    follow_end = min(end_fall + 10, total)
    for f in range(1, follow_end + 1, 2):
        fr = fronts[min(f - 1, len(fronts) - 1)]
        yaw = yaw0 + side * f / FPS * 0.12
        d = Vector((math.cos(yaw), math.sin(yaw), 0))
        key_cam(cam, tgt, f, fr + d * 5.2 + Vector((0, 0, 3.4)), fr + Vector((0, 0, 0.3)))
    # crane up to show the whole pattern from above
    reveal = total - follow_end
    f0 = follow_end
    c0 = cam.location.copy()
    t0 = tgt.location.copy()
    top = centre + Vector((0.01, -0.01, fit_distance(cam, span, span) * 1.02))
    steps = max(2, reveal // 2)
    for k in range(steps + 1):
        u = smoothstep(min(1.0, k / max(1, steps - int(FPS * 1.2 / 2))))
        f = f0 + k * 2
        if f > total:
            break
        key_cam(cam, tgt, f, c0.lerp(top, u), t0.lerp(centre, u))
    return cam


def camera_static_push(cam, tgt, total, start, end, t0, t1):
    for f in range(1, total + 1, 3):
        u = smoothstep(f / total)
        key_cam(cam, tgt, f, start.lerp(end, u), t0.lerp(t1, u))


def camera_for(kind, info, pos, tilt, total, end_fall, rng):
    if kind == "dominoes":
        return camera_dominoes(info, pos, tilt, end_fall, total, rng)
    if kind == "plinko":
        cam, tgt = make_camera(50)
        cam.data.dof.aperture_fstop = 8
        w, h = info["bounds"]
        c = info["centre"]
        d = fit_distance(cam, w, h) * 1.06
        camera_static_push(cam, tgt, total, c + Vector((0, -d, 0.15)), c + Vector((0, -d * 0.9, -0.1)), c, c + Vector((0, 0, -0.2)))
        return cam
    if kind == "pour":
        cam, tgt = make_camera(45)
        cam.data.dof.aperture_fstop = 3.5
        c = info["centre"]
        a0 = rng.uniform(0, math.pi * 2)
        for f in range(1, total + 1, 3):
            a = a0 + f / total * math.radians(55)
            dist = 5.6 - 0.8 * smoothstep(f / total)
            key_cam(cam, tgt, f, c + Vector((math.cos(a) * dist, math.sin(a) * dist, 2.6)), c + Vector((0, 0, 0.35)))
        return cam
    if kind == "smash":
        cam, tgt = make_camera(30)
        cam.data.dof.aperture_fstop = 5.6
        c = info["centre"]
        hgt = info["height"]
        side = rng.choice([-1, 1])
        a0 = math.radians(-90 + side * rng.uniform(35, 55))
        dist = max(7.0, hgt * 2.0)
        for f in range(1, total + 1, 3):
            u = smoothstep(f / total)
            a = a0 + side * math.radians(25) * u
            dd = dist * (1.0 - 0.12 * u)
            key_cam(cam, tgt, f, c + Vector((math.cos(a) * dd, math.sin(a) * dd, hgt * 0.15 + 0.6)),
                    c + Vector((0, 0, 0.2 - 0.25 * u * hgt * 0.2)))
        return cam
    # stairs: follow where the things are, from the side
    cam, tgt = make_camera(35)
    cam.data.dof.aperture_fstop = 4.0
    cents = []
    for f in range(len(pos)):
        live = [p for p, s in zip(pos[f], speeds(pos, f)) if not parked(p) and s > 0.3]
        if live:
            c = Vector((0, 0, 0))
            for p in live:
                c += p
            cents.append(c / len(live))
        else:
            cents.append(cents[-1] if cents else info["centre"])
    cents = smooth_track([info["centre"].lerp(c, 0.55) for c in cents], 0.03)
    for f in range(1, total + 1, 2):
        c = cents[min(f - 1, len(cents) - 1)]
        key_cam(cam, tgt, f, c + Vector((-2.2, -7.4, 3.0)), c + Vector((0.4, 0, -0.2)))
    return cam


# ----------------------------------------------------------------- impacts (for the sound design)

def impacts(scene, cam, pos, top, total):
    """When things hit: a sudden change of speed of a body's centre or top point."""
    thr = {"wood": 0.9, "marble": 0.55, "stone": 0.9, "plastic": 0.7, "heavy": 1.2}
    events = []
    last_hit = [-99] * len(DYNAMIC)
    prev_v = [None] * len(DYNAMIC)
    for f in range(2, min(total, len(pos) - 1) + 1):
        i0, i1 = f - 2, f - 1
        for j, (o, kind, _off) in enumerate(DYNAMIC):
            a, b = pos[i0][j], pos[i1][j]
            if parked(a) or parked(b):
                prev_v[j] = None
                continue
            v = (b - a) * FPS
            vt = (top[i1][j] - top[i0][j]) * FPS
            if prev_v[j] is not None:
                dv = max((v - prev_v[j][0]).length, (vt - prev_v[j][1]).length)
                if dv > thr.get(kind, 0.8) and f - last_hit[j] > 3:
                    last_hit[j] = f
                    events.append([f, j, kind, dv])
            prev_v[j] = (v, vt)
    # where on screen, for stereo
    out = []
    for f, j, kind, dv in events:
        scene.frame_set(f)
        p = pos[f - 1][j]
        try:
            sc = world_to_camera_view(scene, cam, p)
            inside = 0 <= sc.x <= 1 and 0 <= sc.y <= 1 and sc.z > 0
            pan = max(-0.85, min(0.85, (sc.x - 0.5) * 1.7))
            dist = sc.z
        except Exception:
            inside, pan, dist = True, 0.0, 6.0
        out.append({"t": round((f - 1) / FPS, 4), "s": round(dv, 3), "k": kind, "x": round(pan, 3),
                    "on": inside, "d": round(dist, 2)})
    return out


# ----------------------------------------------------------------- main

def build(plan):
    rng = random.Random(int(plan.get("seed", 1)))
    scene = bpy.context.scene
    bpy.ops.rigidbody.world_add()
    rw = scene.rigidbody_world
    rw.substeps_per_frame = int(plan.get("substeps", 12))
    rw.solver_iterations = int(plan.get("iterations", 20))
    colors, dark = studio(plan.get("palette", "candy"), rng, plan.get("focus_size", 6))
    ground()
    recipe = RECIPES[plan["recipe"]]
    info = recipe(plan, colors, rng)
    return scene, info, rng


def first_motion(pos, start=1, thr=0.4, ignore=()):
    for f in range(start, len(pos)):
        sp = speeds(pos, f)
        if any(s > thr for j, s in enumerate(sp) if j not in ignore):
            return f
    return None


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", default="final", choices=["final", "draft", "preview"])
    ap.add_argument("--assets", default="")
    ap.add_argument("--save-blend", default="")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args(argv)
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    work = os.path.dirname(os.path.abspath(args.plan))

    progress("blender", 2, f"Blender {bpy.app.version_string}: building the scene")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene, info, rng = build(plan)
    kind = info["kind"]
    max_frames = int(float(plan.get("max_seconds", 45)) * FPS)
    scene.frame_start = 1

    def report(stage, a, b):
        return lambda u: progress("blender", a + (b - a) * u, stage)

    progress("blender", 5, "Simulating the physics")
    t0 = time.time()
    bake(scene, max_frames)
    progress("blender", 30, f"Physics simulated in {time.time() - t0:.0f} s; reading the motion")
    pos, top, tilt = sample(scene, max_frames, report("Reading the motion", 30, 45))

    # slow motion at the big moment (smash): find the hit, re-simulate with a slow-down around it
    if kind == "smash" and plan.get("slowmo", True):
        ball_j = next(j for j, (o, _k, _o) in enumerate(DYNAMIC) if o.name == "wrecking_ball")
        hit = first_motion(pos, 2, 0.6, ignore={ball_j})
        if hit:
            rw = scene.rigidbody_world
            a, b = hit - 4, hit + int(FPS * 1.1)
            for f_, v in ((1, 1.0), (a - 6, 1.0), (a, 0.22), (b, 0.22), (b + 14, 1.0)):
                rw.time_scale = v
                rw.keyframe_insert("time_scale", frame=max(1, f_))
            progress("blender", 46, "Adding slow motion at the impact")
            bake(scene, max_frames)
            pos, top, tilt = sample(scene, max_frames, report("Reading the motion", 46, 55))
            info["hit"] = hit

    # how long the video is
    if kind == "dominoes":
        firsts = []
        for j in range(len(DYNAMIC)):
            fj = next((f for f in range(len(tilt)) if tilt[f][j] > 60), None)
            if fj is not None:
                firsts.append(fj)
        end_fall = max(firsts) if firsts else max_frames // 2
        done = len(firsts)
        info["counter"] = sorted(f + 1 for f in firsts)
        total = min(max_frames, end_fall + int(FPS * 4.2))
        info["fell"] = done
    else:
        after = info.get("release_end", 30)
        end_fall = settle_frame(pos, after)
        total = min(max_frames, end_fall + int(FPS * 1.8))
    total = max(total, int(FPS * 8))
    scene.frame_end = total
    cam = camera_for(kind, info, pos, tilt, total, end_fall, rng)

    if kind in ("plinko", "pour") and "counter" not in info:   # count balls as they come in
        info["counter"] = sorted(next((f + 1 for f in range(len(pos)) if not parked(pos[f][j])), total)
                                 for j in range(len(DYNAMIC)))
        info["counter"] = [c for c in info["counter"] if c <= total]
    hits = impacts(scene, cam, pos, top, total)
    with open(os.path.join(work, "impacts.json"), "w", encoding="utf-8") as f:
        json.dump({"frames": total, "fps": FPS, "events": hits, "kind": kind,
                   "fell": info.get("fell"), "hit": info.get("hit"), "count": len(DYNAMIC),
                   "counter": info.get("counter", [])}, f)
    configure_render(scene, args.mode, plan)
    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.save_blend))
    progress("blender", 100, f"Scene ready: {total / FPS:.1f} s")

    os.makedirs(args.out, exist_ok=True)
    started = time.time()
    if args.mode == "preview":
        stills = []
        picks = [0.15, 0.45, 0.75, 0.98]
        for i, u in enumerate(picks):
            scene.frame_set(max(1, int(total * u)))
            path = os.path.join(args.out, f"shot_{i + 1:02d}.png")
            scene.render.filepath = path
            bpy.ops.render.render(write_still=True)
            stills.append(path)
            progress("preview", (i + 1) / len(picks) * 100, f"Preview {i + 1} of {len(picks)}")
        emit("done", stills=stills, frames=total, seconds=round(total / FPS, 1), events=len(hits))
        return

    scene.render.use_overwrite = not args.resume
    state = {"n": len([x for x in os.listdir(args.out) if x.startswith("f_")])}
    state["start"] = state["n"]

    def on_frame(_s, *_a):
        state["n"] += 1
        el = time.time() - started
        left = el / max(1, state["n"] - state["start"]) * (total - state["n"])
        progress("render", min(100, state["n"] / total * 100),
                 f"Rendering frame {state['n']} of {total} (about {int(left // 60)} min {int(left % 60)} s left)")

    bpy.app.handlers.render_post.append(on_frame)
    scene.render.filepath = os.path.join(args.out, "f_")
    bpy.ops.render.render(animation=True)
    emit("done", frames=total, seconds=round(total / FPS, 1), events=len(hits))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        warn(traceback.format_exc())
        emit("error", message=str(e))
        sys.exit(1)
