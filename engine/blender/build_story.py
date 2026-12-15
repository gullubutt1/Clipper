"""
Reel Studio - 3D story builder (runs INSIDE Blender).

    blender -b --factory-startup -P build_story.py -- --plan plan.json --out OUT_DIR --mode final

Reads a plan made by engine/story.py (the script Claude wrote, plus the exact
frame range of every shot) and builds one Blender scene:

  * every location is a small minimalist set, placed far apart on the X axis
  * characters are faceless mannequins (or the user's own models from the assets folder)
  * props are simple clay shapes (or the user's own models)
  * every shot gets its own animated camera, switched by timeline markers
  * clues can glow with a red outline during the shots that point at them

Modes:  final / draft -> PNG frames in OUT_DIR/frames
        preview       -> one PNG still per shot in OUT_DIR/stills

Progress goes to stdout as one JSON object per line, like the rest of the engine.
"""

import argparse
import json
import math
import os
import random
import re
import sys
import time

import bpy  # bpy first: in the standalone bpy module, bmesh only exists after it
import bmesh
from mathutils import Vector

FPS = 30
SPACING = 60.0          # metres between sets on the X axis
OFFSCREEN = Vector((0, 0, -200))


# ----------------------------------------------------------------- messaging

def emit(kind, **data):
    data["type"] = kind
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def progress(step, pct=None, message=""):
    emit("progress", step=step, pct=None if pct is None else round(max(0, min(100, pct)), 1), message=message)


def warn(msg):
    sys.stderr.write("[story] " + str(msg) + "\n")
    sys.stderr.flush()


# ----------------------------------------------------------------- colours + materials

NAMED_COLORS = {
    "red": "#a8322d", "maroon": "#5e1d22", "pink": "#c97a8a", "orange": "#c8662e",
    "mustard": "#c59a2c", "yellow": "#d9b43a", "olive": "#6b6b35", "green": "#3f6b46",
    "teal": "#2f6b6b", "blue": "#3561a0", "navy": "#1f2d4d", "purple": "#5b3f7a",
    "brown": "#5b3d2a", "tan": "#b08d63", "beige": "#c9b79a", "white": "#e8e4dc",
    "grey": "#7c7d80", "gray": "#7c7d80", "charcoal": "#2e2f33", "black": "#18181b",
}
SKIN = {"light": "#d8b99a", "medium": "#b48a66", "dark": "#6e4a33", "clay": "#c9b8a3"}
ACCENT = "#d0262d"


def hex_rgb(value, fallback="#7c7d80"):
    v = (value or "").strip().lower()
    v = NAMED_COLORS.get(v, v)
    if not (v.startswith("#") and len(v) == 7):
        v = fallback
    try:
        rgb = tuple(int(v[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except ValueError:
        rgb = tuple(int(fallback[i:i + 2], 16) / 255 for i in (1, 3, 5))
    # sRGB -> linear
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)


def _input(node, *names):
    for n in names:
        if n in node.inputs:
            return node.inputs[n]
    return None


_MATS = {}


def material(name, color, rough=0.6, metal=0.0, emission=None, strength=0.0, transmission=0.0):
    key = (name, color, rough, metal, emission, strength, transmission)
    if key in _MATS:
        return _MATS[key]
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        out = nt.nodes.get("Material Output") or nt.nodes.new("ShaderNodeOutputMaterial")
        nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
    bsdf.inputs["Base Color"].default_value = (*hex_rgb(color), 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    if emission:
        inp = _input(bsdf, "Emission Color", "Emission")
        if inp:
            inp.default_value = (*hex_rgb(emission), 1.0)
        inp = _input(bsdf, "Emission Strength")
        if inp:
            inp.default_value = strength
    if transmission:  # glassy look without real transmission (keeps renders clean and fast)
        bsdf.inputs["Roughness"].default_value = min(rough, 0.08)
        inp = _input(bsdf, "Specular IOR Level", "Specular")
        if inp:
            inp.default_value = 0.9
    m.diffuse_color = (*hex_rgb(color), 1.0)
    _MATS[key] = m
    return m


_IMAGES = {}


def _image(path, non_color=False):
    key = (path, non_color)
    if key not in _IMAGES:
        img = bpy.data.images.load(path, check_existing=True)
        if non_color:
            try:
                img.colorspace_settings.name = "Non-Color"
            except Exception:
                pass
        _IMAGES[key] = img
    return _IMAGES[key]


def textured_material(name, tex, tint=None, tint_amount=0.55, rough_bias=0.0):
    """PBR material from downloaded textures (diffuse / normal / roughness), box-projected in metres."""
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    coord = nt.nodes.new("ShaderNodeTexCoord")
    mapping = nt.nodes.new("ShaderNodeMapping")
    size = float(tex.get("scale", 2.0))
    mapping.inputs["Scale"].default_value = (1 / size, 1 / size, 1 / size)
    nt.links.new(coord.outputs["Object"], mapping.inputs["Vector"])

    def img_node(path, non_color):
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = _image(path, non_color)
        n.projection = "BOX"
        n.projection_blend = 0.3
        nt.links.new(mapping.outputs["Vector"], n.inputs["Vector"])
        return n

    if tex.get("diff"):
        d = img_node(tex["diff"], False)
        if tint:
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.blend_type = "MULTIPLY"
            mix.inputs[0].default_value = tint_amount
            nt.links.new(d.outputs["Color"], mix.inputs[6])
            mix.inputs[7].default_value = (*hex_rgb(tint), 1.0)
            nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
        else:
            nt.links.new(d.outputs["Color"], bsdf.inputs["Base Color"])
    if tex.get("rough"):
        r = img_node(tex["rough"], True)
        if rough_bias:
            add = nt.nodes.new("ShaderNodeMath")
            add.operation = "ADD"
            add.use_clamp = True
            add.inputs[1].default_value = rough_bias
            nt.links.new(r.outputs["Color"], add.inputs[0])
            nt.links.new(add.outputs[0], bsdf.inputs["Roughness"])
        else:
            nt.links.new(r.outputs["Color"], bsdf.inputs["Roughness"])
    if tex.get("nor"):
        n = img_node(tex["nor"], True)
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.inputs["Strength"].default_value = 0.8
        nt.links.new(n.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    return m


USER_MATS = {}   # "floor" / "wall" / "wood" / "metal" / "fabric" -> [materials from assets/materials.blend]


def load_user_materials(assets_dir):
    path = os.path.join(assets_dir or "", "materials.blend")
    if not assets_dir or not os.path.exists(path):
        return
    try:
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.materials = list(src.materials)
    except Exception as e:
        warn(f"Could not read materials.blend: {e}")
        return
    for m in dst.materials:
        if m is None:
            continue
        kind = m.name.lower().split("_")[0]
        if kind in ("floor", "wall", "wood", "metal", "fabric"):
            USER_MATS.setdefault(kind, []).append(m)
    warn(f"Loaded your materials: { {k: len(v) for k, v in USER_MATS.items()} }")


def outline_material():
    if "Outline" in bpy.data.materials:
        return bpy.data.materials["Outline"]
    m = material("Outline", "#000000", rough=1.0, emission=ACCENT, strength=2.2)
    try:
        m.use_backface_culling = True
    except Exception:
        pass
    return m


# ----------------------------------------------------------------- geometry helpers

def collection():
    return bpy.context.scene.collection


def empty(name, loc=(0, 0, 0), parent=None):
    o = bpy.data.objects.new(name, None)
    o.empty_display_size = 0.2
    collection().objects.link(o)
    o.location = loc
    if parent:
        o.parent = parent
    return o


def mesh(name, kind, size, loc=(0, 0, 0), rot=(0, 0, 0), mat=None, parent=None, bevel=0.0, segments=24):
    sx, sy, sz = size
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    if kind == "box":
        bmesh.ops.create_cube(bm, size=1.0)
    elif kind in ("cyl", "cone"):
        bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segments,
                              radius1=0.5, radius2=0.5 if kind == "cyl" else 0.0, depth=1.0)
    elif kind == "sphere":
        bmesh.ops.create_uvsphere(bm, u_segments=segments, v_segments=max(8, segments // 2), radius=0.5)
    elif kind == "ico":
        bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.5)
    elif kind == "torus":
        ring, tube = 0.5, 0.12
        verts = []
        n1, n2 = segments, 10
        for i in range(n1):
            a = 2 * math.pi * i / n1
            row = []
            for j in range(n2):
                b = 2 * math.pi * j / n2
                r = ring + tube * math.cos(b)
                row.append(bm.verts.new((r * math.cos(a), r * math.sin(a), tube * math.sin(b))))
            verts.append(row)
        for i in range(n1):
            for j in range(n2):
                bm.faces.new((verts[i][j], verts[(i + 1) % n1][j], verts[(i + 1) % n1][(j + 1) % n2],
                              verts[i][(j + 1) % n2]))
    for v in bm.verts:
        v.co = Vector((v.co.x * sx, v.co.y * sy, v.co.z * sz))
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    if kind in ("sphere", "torus", "ico") or kind in ("cyl", "cone"):
        for p in me.polygons:
            p.use_smooth = kind != "ico" and (kind in ("sphere", "torus") or abs(p.normal.z) < 0.5)
    o = bpy.data.objects.new(name, me)
    collection().objects.link(o)
    o.location = loc
    o.rotation_euler = rot
    if mat:
        me.materials.append(mat)
    if parent:
        o.parent = parent
    if bevel > 0:
        b = o.modifiers.new("Bevel", "BEVEL")
        b.width = bevel
        b.segments = 3
        try:
            b.limit_method = "ANGLE"
        except Exception:
            pass
    return o


def text(name, body, loc, size=0.2, mat=None, rot=(math.radians(90), 0, 0), parent=None):
    cu = bpy.data.curves.new(name, "FONT")
    cu.body = body
    cu.size = size
    cu.extrude = 0.01
    cu.align_x = "CENTER"
    cu.align_y = "CENTER"
    o = bpy.data.objects.new(name, cu)
    collection().objects.link(o)
    o.location = loc
    o.rotation_euler = rot
    if mat:
        cu.materials.append(mat)
    if parent:
        o.parent = parent
    return o


def world_pos(obj):
    bpy.context.view_layer.update()
    return obj.matrix_world.translation.copy()


# ----------------------------------------------------------------- keyframes

def set_interp(kind):
    try:
        bpy.context.preferences.edit.keyframe_new_interpolation_type = kind
    except Exception:
        pass


def force_constant(idb, path=None):
    """Make keys jump instead of blend. (Blender doesn't always honour the 'new keys are constant'
    preference, e.g. on lights and material sockets, so set each key explicitly.)"""
    ad = getattr(idb, "animation_data", None)
    if not ad or not ad.action:
        return
    try:
        fcs = action_fcurves(ad.action)
    except NameError:
        return
    for fc in fcs:
        if path is None or fc.data_path == path:
            for kp in fc.keyframe_points:
                kp.interpolation = "CONSTANT"


def key(obj, path, frame, constant=False):
    """Keyframe the current value of obj.<path>; constant=True makes it jump instead of blend."""
    if constant:
        set_interp("CONSTANT")
    try:
        obj.keyframe_insert(data_path=path, frame=frame)
    finally:
        if constant:
            set_interp("BEZIER")
            force_constant(obj, path)


# ----------------------------------------------------------------- user assets

ASSET_EXTS = (".glb", ".gltf", ".fbx", ".obj", ".blend")


def find_asset(assets_dir, folder, *names):
    if not assets_dir:
        return None
    base = os.path.join(assets_dir, folder)
    if not os.path.isdir(base):
        return None
    files = {f.lower(): os.path.join(base, f) for f in os.listdir(base)}
    for n in names:
        if not n:
            continue
        n = str(n).lower().strip().replace(" ", "_")
        for ext in ASSET_EXTS:
            if n + ext in files:
                return files[n + ext]
    return None


def import_asset(path, name, target_size, axis="max"):
    """Import a model file, put it under one empty, scale it to target_size, feet on the floor."""
    before = set(bpy.data.objects)
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".glb", ".gltf"):
            bpy.ops.import_scene.gltf(filepath=path)
        elif ext == ".fbx":
            bpy.ops.import_scene.fbx(filepath=path)
        elif ext == ".obj":
            bpy.ops.wm.obj_import(filepath=path)
        elif ext == ".blend":
            with bpy.data.libraries.load(path, link=False) as (src, dst):
                dst.objects = list(src.objects)
            for o in dst.objects:
                if o is not None and o.name not in collection().objects:
                    collection().objects.link(o)
    except Exception as e:
        warn(f"Could not import {path}: {e}")
        return None
    new = [o for o in bpy.data.objects if o not in before]
    if not new:
        return None
    root = empty(name)
    for o in new:
        if o.parent is None:
            o.parent = root
    bpy.context.view_layer.update()
    lo = Vector((1e9, 1e9, 1e9))
    hi = Vector((-1e9, -1e9, -1e9))
    for o in new:
        if o.type != "MESH":
            continue
        for c in o.bound_box:
            w = o.matrix_world @ Vector(c)
            lo = Vector((min(lo.x, w.x), min(lo.y, w.y), min(lo.z, w.z)))
            hi = Vector((max(hi.x, w.x), max(hi.y, w.y), max(hi.z, w.z)))
    if lo.x > hi.x:
        return root
    dims = hi - lo
    ref = dims.z if axis == "height" else max(dims)
    s = target_size / ref if ref > 1e-6 else 1.0
    centre = (lo + hi) / 2
    for o in new:
        if o.parent is root:
            o.location = (o.location - Vector((centre.x, centre.y, lo.z))) * s
            o.scale = o.scale * s
    root["imported_meshes"] = [o.name for o in new if o.type == "MESH"]
    # play the first animation that came with it (e.g. a Mixamo FBX)
    for o in new:
        if o.type == "ARMATURE" and o.animation_data and o.animation_data.action:
            o.animation_data.action.use_cyclic = True if hasattr(o.animation_data.action, "use_cyclic") else None
    return root


# ----------------------------------------------------------------- outline (clue highlight)

def add_outline(obj_list, shots_on, thickness=0.018):
    """Red glowing outline (inverted hull) that only shows during the given frame ranges.
    The modifier is switched on/off (a stepped key, never blended) and sized in world units,
    so it also works on imported rigs that are scaled down 100x."""
    omat = outline_material()
    bpy.context.view_layer.update()
    for o in obj_list:
        if o.type not in ("MESH", "FONT"):
            continue
        mats = o.data.materials
        offset = len(mats)
        mats.append(omat)
        mod = o.modifiers.new("Outline", "SOLIDIFY")
        mod.use_flip_normals = True
        mod.offset = 1.0
        mod.material_offset = offset
        try:
            mod.use_rim = False
        except Exception:
            pass
        sc = o.matrix_world.to_scale()
        world = max(1e-6, (abs(sc.x) + abs(sc.y) + abs(sc.z)) / 3)
        mod.thickness = thickness / world
        for attr in ("show_render", "show_viewport"):
            path = f'modifiers["Outline"].{attr}'
            setattr(mod, attr, False)
            o.keyframe_insert(data_path=path, frame=1)
            for (a, b) in shots_on:
                setattr(mod, attr, True)
                o.keyframe_insert(data_path=path, frame=a)
                setattr(mod, attr, False)
                o.keyframe_insert(data_path=path, frame=b + 1)


def mesh_children(root):
    out = []
    stack = [root]
    while stack:
        o = stack.pop()
        if o.type in ("MESH", "FONT"):
            out.append(o)
        stack.extend(o.children)
    return out


# ----------------------------------------------------------------- sets (locations)

PALETTES = {
    "apartment": dict(floor="#5a4636", wall="#8a8073", trim="#3a332c", accent="#6b3b32"),
    "office":    dict(floor="#3b3e44", wall="#7d8580", trim="#2a2c30", accent="#3d5a73"),
    "museum":    dict(floor="#b9b2a6", wall="#4a3f45", trim="#2a2428", accent="#8a6d3b"),
    "alley":     dict(floor="#2b2c2e", wall="#5a3a33", trim="#1d1d1f", accent="#4a5a3a"),
    "study":     dict(floor="#4a3426", wall="#3f4a3c", trim="#2a2019", accent="#7a2e2a"),
    "vault":     dict(floor="#3a3c40", wall="#55595f", trim="#2a2c30", accent="#a08a55"),
    "kitchen":   dict(floor="#c9c2b6", wall="#8fa39a", trim="#4a4a46", accent="#c06a3a"),
    "lineup":    dict(floor="#202124", wall="#3a3d42", trim="#e8e4dc", accent=ACCENT),
    "hallway":   dict(floor="#4a4038", wall="#9a8e7c", trim="#3a3028", accent="#6b2e2a"),
    "bedroom":   dict(floor="#5a4636", wall="#7e8a92", trim="#33302c", accent="#5d4a6e"),
    "hotel":     dict(floor="#463c3a", wall="#a69a86", trim="#2f2a26", accent="#2f4a5a"),
    "street":    dict(floor="#26272a", wall="#5a3a33", trim="#18181a", accent="#3a4a5a"),
    "stairwell": dict(floor="#5a5a58", wall="#8a8c86", trim="#3a3a38", accent="#7a6a3a"),
    "exterior":  dict(floor="#26272a", wall="#4a3a34", trim="#18181a", accent="#8a7a5a"),
}
OUTDOOR = ("alley", "street", "exterior")
LOCATION_TYPES = list(PALETTES)

PLACES = {   # kept near the middle: a vertical frame is narrow
    "left": (-1.1, 3.3), "center": (0.0, 3.7), "right": (1.1, 3.3),
    "back": (0.0, 5.6), "front": (0.0, 2.1), "door": (-3.3, 2.4),
    "back_left": (-1.5, 5.3), "back_right": (1.5, 5.3),
}

W, D, H = 8.0, 7.0, 3.2   # room width, depth, wall height


class Location:
    def __init__(self, lid, ltype, mood, origin):
        self.id = lid
        self.type = ltype if ltype in PALETTES else "apartment"
        self.mood = mood
        self.origin = Vector(origin)
        self.root = empty(f"SET_{lid}", origin)
        self.slots = {}     # name -> (x, y, z) local surface points for props
        self.chair = None   # (x, y, facing angle)
        self.slot_use = {}
        self.places = dict(PLACES)
        self.textures = {}  # "floor" / "wall" / "furniture" -> downloaded texture set
        self.custom = False  # True when the set comes from the user's own .blend
        self.ceiling = False
        self.features = {}   # name -> (local position, size, direction the camera should look from)
        self.door_hinge = None
        self.weather = "clear"
        self.window = None
        self.outside_mat = None

    def feature(self, name, pos, size, normal=(0, -1, 0)):
        self.features[name] = (Vector(pos), size, Vector(normal).normalized())

    def surface(self, kind, color, rough=0.6, tint=None):
        """Best material for a surface: the user's materials.blend, then downloaded textures, then flat colour."""
        user_kind = {"furniture": "wood"}.get(kind, kind)
        pool = USER_MATS.get(user_kind)
        if pool:
            return pool[sum(map(ord, self.id + kind)) % len(pool)]
        tex = self.textures.get(kind)
        if tex:
            key = ("tex", self.id, kind)
            if key not in _MATS:
                _MATS[key] = textured_material(f"{self.id}_{kind}", tex, tint=tint)
            return _MATS[key]
        return material(f"{self.id}_{kind}", color, rough=rough)

    def p(self, x, y, z=0.0):
        return self.origin + Vector((x, y, z))

    def slot(self, name):
        name = (name or "").lower()
        for cand in (name, {"desk": "table", "counter": "table", "pedestal": "table",
                            "shelf": "table", "hand": "table"}.get(name, "table"), "table", "floor"):
            if cand in self.slots:
                n = self.slot_use.get(cand, 0)
                self.slot_use[cand] = n + 1
                x, y, z = self.slots[cand]
                dx = (0, 0.38, -0.38, 0.76, -0.76)[n % 5]
                return Vector((x + dx, y, z)), cand
        return Vector((0, 3.0, 0)), "floor"


def build_room(loc, pal, back=True, left=True, right=True, door=True):
    r = loc.root
    floor = loc.surface("floor", pal["floor"], rough=0.55)
    wall = loc.surface("wall", pal["wall"], rough=0.85, tint=pal["wall"])
    trim = material(f"{loc.id}_trim", pal["trim"], rough=0.5)
    mesh("floor", "box", (W + 6, D + 8, 0.1), (0, D / 2 - 1, -0.05), mat=floor, parent=r)
    if back:
        mesh("wall_back", "box", (W, 0.2, H), (0, D + 0.1, H / 2), mat=wall, parent=r)
        mesh("base_back", "box", (W, 0.05, 0.12), (0, D - 0.02, 0.06), mat=trim, parent=r)
    if left:
        mesh("wall_left", "box", (0.2, D + 2, H), (-W / 2 - 0.1, D / 2 - 0.5, H / 2), mat=wall, parent=r)
        if door:
            # the door swings on a hinge so stories can open, close and lock it
            mesh("door_frame", "box", (0.1, 1.2, 2.32), (-W / 2 + 0.01, 2.4, 1.16), mat=trim, parent=r)
            hinge = empty("door_hinge", (-W / 2 + 0.07, 1.9, 0), r)
            dmat = material(f"{loc.id}_door", "#4a3528", rough=0.5)
            mesh("door", "box", (0.06, 1.0, 2.2), (0, 0.5, 1.1), mat=dmat, parent=hinge, bevel=0.01)
            brass = material("brass", "#b08a45", rough=0.3, metal=1.0)
            mesh("door_knob", "sphere", (0.07, 0.07, 0.07), (0.06, 0.88, 1.0), mat=brass, parent=hinge)
            mesh("door_lock", "box", (0.02, 0.06, 0.1), (0.04, 0.88, 1.12), mat=brass, parent=hinge)
            loc.door_hinge = hinge
            loc.feature("door", (-W / 2 + 0.1, 2.78, 1.05), 0.45, (1, 0, 0))
    if right:
        mesh("wall_right", "box", (0.2, D + 2, H), (W / 2 + 0.1, D / 2 - 0.5, H / 2), mat=wall, parent=r)
    if back and left and right:
        # a ceiling closes the black void above the set in vertical shots
        ceil = material(f"{loc.id}_ceiling", "#5d5a55", rough=0.9)
        mesh("ceiling", "box", (W + 0.4, D + 2.6, 0.1), (0, D / 2 - 0.8, H + 0.05), mat=ceil, parent=r)
        mesh("cornice", "box", (W, 0.12, 0.12), (0, D - 0.06, H - 0.06), mat=trim, parent=r)
        panel = material("ceiling_light", "#fff1dc", 0.5, emission="#fff1dc", strength=3.0)
        mesh("ceiling_light", "box", (1.4, 0.7, 0.04), (0, 3.9, H - 0.02), mat=panel, parent=r)
        loc.ceiling = True
    loc.slots["floor"] = (0.9, 2.6, 0.0)


def build_set(loc):
    pal = PALETTES[loc.type]
    r = loc.root
    wood = loc.surface("furniture", "#6b4a33", rough=0.45)
    dark = material(f"{loc.id}_dark", pal["trim"], rough=0.5)
    accent = material(f"{loc.id}_accent", pal["accent"], rough=0.6)
    metal = material("steel", "#8d9096", rough=0.3, metal=1.0)
    cloth = material(f"{loc.id}_cloth", "#c9c0b0", rough=0.9)
    t = loc.type

    if t == "lineup":
        build_room(loc, pal, left=False, right=False, door=False)
        white = material("lineup_lines", "#e8e4dc", rough=0.6)
        for i in range(8):
            z = 1.2 + i * 0.15
            wide = 0.012 if i % 2 else 0.022
            mesh(f"line{i}", "box", (W - 1, 0.01, wide), (0, D - 0.005, z), mat=white, parent=r)
        for i, h in enumerate(("5'", "6'", "7'")):
            text(f"h{i}", h, (-3.5, D - 0.01, 1.5 + i * 0.3), size=0.12, mat=white, parent=r)
        return

    if t in ("street", "exterior"):
        build_room(loc, pal, back=False, left=False, right=False, door=False)
    else:
        build_room(loc, pal, back=(t != "alley"))

    if t == "apartment":
        mesh("sofa_base", "box", (2.4, 0.9, 0.45), (0, 6.3, 0.225), mat=accent, parent=r, bevel=0.06)
        mesh("sofa_back", "box", (2.4, 0.25, 0.55), (0, 6.75, 0.7), mat=accent, parent=r, bevel=0.06)
        for sx in (-1.3, 1.3):
            mesh("sofa_arm", "box", (0.25, 0.9, 0.65), (sx, 6.3, 0.32), mat=accent, parent=r, bevel=0.06)
        mesh("rug", "box", (3.2, 2.2, 0.01), (0, 4.6, 0.005), mat=material(f"{loc.id}_rug", "#7a6a55", 0.95), parent=r)
        mesh("table", "box", (1.2, 0.7, 0.06), (0, 4.6, 0.42), mat=wood, parent=r, bevel=0.02)
        for dx in (-0.5, 0.5):
            for dy in (-0.27, 0.27):
                mesh("leg", "box", (0.05, 0.05, 0.4), (dx, 4.6 + dy, 0.2), mat=wood, parent=r)
        mesh("side_table", "box", (0.6, 0.5, 0.7), (-3.1, 6.4, 0.35), mat=wood, parent=r, bevel=0.02)
        mesh("lamp_stem", "cyl", (0.04, 0.04, 0.5), (-3.1, 6.4, 0.95), mat=metal, parent=r)
        mesh("lamp_shade", "cone", (0.45, 0.45, 0.35), (-3.1, 6.4, 1.3), mat=cloth, parent=r)
        mesh("frame_pic", "box", (1.0, 0.04, 0.7), (1.8, D - 0.02, 1.8), mat=dark, parent=r)
        loc.slots.update(table=(0.15, 4.6, 0.45), shelf=(-3.1, 6.3, 0.7), wall=(-1.6, D - 0.03, 1.7))
        loc.chair = (1.6, 4.6, math.radians(90))
        mesh("chair_seat", "box", (0.55, 0.55, 0.08), (2.0, 4.6, 0.45), mat=wood, parent=r, bevel=0.02)
        mesh("chair_back", "box", (0.08, 0.55, 0.6), (2.27, 4.6, 0.78), mat=wood, parent=r)
        loc.lamp = (-3.1, 6.4, 1.25)

    elif t == "office":
        mesh("desk_top", "box", (2.0, 0.9, 0.06), (0, 5.3, 0.76), mat=wood, parent=r, bevel=0.02)
        mesh("desk_side", "box", (0.06, 0.85, 0.74), (-0.95, 5.3, 0.37), mat=wood, parent=r)
        mesh("desk_drawers", "box", (0.5, 0.85, 0.74), (0.7, 5.3, 0.37), mat=wood, parent=r)
        mesh("chair_seat", "box", (0.55, 0.55, 0.08), (0, 6.1, 0.48), mat=dark, parent=r, bevel=0.03)
        mesh("chair_back", "box", (0.55, 0.08, 0.6), (0, 6.38, 0.85), mat=dark, parent=r, bevel=0.03)
        mesh("cabinet", "box", (0.6, 0.7, 1.3), (3.2, 6.3, 0.65), mat=metal, parent=r, bevel=0.01)
        mesh("blinds", "box", (1.8, 0.04, 1.3), (-1.8, D - 0.02, 1.8),
             mat=material("blinds", "#d8d2c4", 0.5, emission="#d8d2c4", strength=0.4), parent=r)
        for i in range(9):
            mesh("slat", "box", (1.82, 0.05, 0.02), (-1.8, D - 0.06, 1.2 + i * 0.15), mat=dark, parent=r)
        mesh("lamp_stem", "cyl", (0.03, 0.03, 0.4), (-0.7, 5.4, 0.99), mat=metal, parent=r)
        mesh("lamp_head", "cone", (0.22, 0.22, 0.15), (-0.7, 5.4, 1.2), mat=accent, parent=r)
        loc.slots.update(table=(0.1, 5.15, 0.79), shelf=(3.2, 6.25, 1.3), wall=(1.6, D - 0.03, 1.8))
        loc.chair = (0, 6.0, math.radians(180))
        loc.lamp = (-0.7, 5.4, 1.15)

    elif t == "museum":
        marble = loc.surface("floor", "#e2ddd3", rough=0.25) if loc.textures.get("floor") else material("marble", "#e2ddd3", rough=0.25)
        for i, x in enumerate((-2.2, 0.0, 2.2)):
            mesh(f"pedestal{i}", "box", (0.6, 0.6, 1.1), (x, 5.2, 0.55), mat=marble, parent=r, bevel=0.02)
        for i, x in enumerate((-2.6, 0.0, 2.6)):
            mesh(f"art_frame{i}", "box", (1.3, 0.06, 1.0), (x, D - 0.03, 2.0), mat=material("gilt", "#a8873f", 0.3, 1.0), parent=r)
            mesh(f"art{i}", "box", (1.1, 0.07, 0.8), (x, D - 0.03, 2.0),
                 mat=material(f"canvas{i}", ("#3d5a73", "#7a2e2a", "#4a5a3a")[i], 0.8), parent=r)
        for x in (-3.0, -1.0, 1.0, 3.0):
            mesh("post", "cyl", (0.08, 0.08, 0.9), (x, 4.0, 0.45), mat=material("brass", "#b08a45", 0.3, 1.0), parent=r)
        mesh("rope", "cyl", (0.03, 0.03, 6.0), (0, 4.0, 0.82), rot=(0, math.radians(90), 0),
             mat=material("velvet", "#7a1f25", 0.9), parent=r)
        mesh("bench", "box", (1.6, 0.5, 0.45), (0, 2.2, 0.225), mat=dark, parent=r, bevel=0.03)
        loc.slots.update(table=(0.0, 5.2, 1.11), pedestal=(0.0, 5.2, 1.11), wall=(0.0, D - 0.07, 2.0))
        loc.chair = (0, 2.2, math.radians(0))
        loc.lamp = (0, 5.2, 2.8)

    elif t == "alley":
        brick = loc.surface("wall", "#5a3a33", 0.9)
        mesh("far_wall", "box", (W, 0.3, 6), (0, D + 6, 3), mat=brick, parent=r)
        mesh("dumpster", "box", (1.6, 0.9, 1.1), (2.9, 4.6, 0.55), mat=material("dumpster", "#2f4a35", 0.6), parent=r, bevel=0.03)
        mesh("lid", "box", (1.65, 0.95, 0.06), (2.9, 4.6, 1.13), mat=dark, parent=r)
        mesh("lamp_post", "cyl", (0.08, 0.08, 3.6), (-3.4, 5.6, 1.8), mat=dark, parent=r)
        mesh("lamp_arm", "box", (0.8, 0.06, 0.06), (-3.05, 5.6, 3.55), mat=dark, parent=r)
        mesh("lamp_bulb", "sphere", (0.18, 0.18, 0.12), (-2.7, 5.6, 3.45),
             mat=material("bulb", "#ffd9a0", 0.3, emission="#ffd9a0", strength=8.0), parent=r)
        mesh("puddle", "cyl", (1.4, 0.9, 0.004), (0.4, 3.0, 0.004), mat=material("puddle", "#0f1216", 0.02, 0.3), parent=r)
        for i in range(3):
            mesh(f"crate{i}", "box", (0.6, 0.6, 0.6), (-2.9, 7.5 + i * 0.1, 0.3 + i * 0.6 * (i < 2)), mat=wood, parent=r, bevel=0.02)
        loc.slots.update(table=(2.9, 4.5, 1.16), wall=(-3.93, 4.0, 1.6), shelf=(-2.9, 7.5, 0.6))
        loc.lamp = (-2.7, 5.6, 3.3)

    elif t == "study":
        mesh("bookcase", "box", (3.0, 0.4, 2.6), (-1.5, D - 0.2, 1.3), mat=wood, parent=r)
        for row in range(5):
            for b in range(14):
                hgt = 0.3 + random.random() * 0.12
                mesh("book", "box", (0.17, 0.3, hgt), (-2.85 + b * 0.2, D - 0.3, 0.12 + row * 0.5 + hgt / 2),
                     mat=material(f"book{(row * 14 + b) % 5}", ("#7a2e2a", "#2f4a35", "#1f2d4d", "#6b4a33", "#a8873f")[(row * 14 + b) % 5], 0.7),
                     parent=r)
        mesh("fireplace", "box", (1.6, 0.5, 1.2), (2.2, D - 0.25, 0.6), mat=material("stone", "#8a8378", 0.8), parent=r, bevel=0.02)
        mesh("fire_hole", "box", (0.9, 0.3, 0.7), (2.2, D - 0.4, 0.4),
             mat=material("embers", "#2a0f05", 0.9, emission="#ff6a1a", strength=3.0), parent=r)
        mesh("desk_top", "box", (1.8, 0.9, 0.07), (0.3, 4.6, 0.78), mat=wood, parent=r, bevel=0.02)
        for dx in (-0.8, 0.8):
            mesh("desk_leg", "box", (0.08, 0.8, 0.75), (0.3 + dx, 4.6, 0.37), mat=wood, parent=r)
        mesh("armchair", "box", (0.9, 0.9, 0.45), (-2.6, 3.4, 0.225), mat=accent, parent=r, bevel=0.08)
        mesh("armchair_back", "box", (0.9, 0.25, 0.7), (-2.6, 3.85, 0.7), mat=accent, parent=r, bevel=0.08)
        mesh("lamp", "cyl", (0.03, 0.03, 0.4), (0.9, 4.7, 1.0), mat=material("brass", "#b08a45", 0.3, 1.0), parent=r)
        mesh("lamp_shade", "cone", (0.3, 0.3, 0.2), (0.9, 4.7, 1.25), mat=material("green_glass", "#2f6b46", 0.3), parent=r)
        loc.slots.update(table=(0.2, 4.5, 0.82), shelf=(2.2, D - 0.3, 1.2), wall=(2.2, D - 0.03, 2.2))
        loc.chair = (-2.6, 3.35, math.radians(0))
        loc.lamp = (0.9, 4.7, 1.2)

    elif t == "vault":
        mesh("vault_door", "cyl", (2.4, 2.4, 0.3), (0, D - 0.1, 1.5), rot=(math.radians(90), 0, 0), mat=metal, parent=r, segments=40)
        mesh("vault_wheel", "torus", (0.7, 0.7, 0.7), (0, D - 0.3, 1.5), rot=(math.radians(90), 0, 0),
             mat=material("brass", "#b08a45", 0.3, 1.0), parent=r)
        for side in (-1, 1):
            for row in range(5):
                for col in range(4):
                    mesh("box", "box", (0.04, 0.55, 0.38), (side * (W / 2 - 0.02), 2.0 + col * 0.6, 0.4 + row * 0.42),
                         mat=material("deposit", "#9a9ea6", 0.35, 1.0), parent=r)
        mesh("table", "box", (1.4, 0.8, 0.06), (0, 4.2, 0.9), mat=metal, parent=r)
        mesh("table_base", "box", (0.3, 0.3, 0.88), (0, 4.2, 0.44), mat=dark, parent=r)
        loc.slots.update(table=(0.1, 4.2, 0.93), wall=(3.95, 3.2, 1.6), shelf=(0, 4.2, 0.93))
        loc.lamp = (0, 4.2, 2.9)

    elif t == "kitchen":
        mesh("counter", "box", (W - 0.4, 0.7, 0.9), (0, D - 0.35, 0.45), mat=material("cabinets", "#e8e4dc", 0.5), parent=r, bevel=0.01)
        mesh("counter_top", "box", (W - 0.4, 0.75, 0.05), (0, D - 0.37, 0.92), mat=dark, parent=r)
        mesh("fridge", "box", (0.9, 0.75, 2.0), (-3.3, D - 0.4, 1.0), mat=material("fridge", "#cfd3d6", 0.3, 0.6), parent=r, bevel=0.03)
        mesh("island", "box", (1.6, 0.9, 0.9), (0.5, 4.0, 0.45), mat=wood, parent=r, bevel=0.02)
        for i in range(3):
            mesh("pan", "cyl", (0.3, 0.3, 0.05), (1.0 + i * 0.5, D - 0.03, 1.8), rot=(math.radians(90), 0, 0), mat=metal, parent=r)
        loc.slots.update(table=(0.5, 3.95, 0.92), counter=(1.6, D - 0.4, 0.95), shelf=(-1.2, D - 0.4, 0.95),
                         wall=(-1.0, D - 0.03, 1.8))
        loc.lamp = (0.5, 4.0, 2.8)

    elif t == "hallway":
        mesh("runner", "box", (1.4, 6.0, 0.01), (0, 3.6, 0.006), mat=accent, parent=r)
        ndoor = material(f"{loc.id}_ndoor", "#3a2a20", 0.5)
        brass = material("brass", "#b08a45", rough=0.3, metal=1.0)
        for i, x in enumerate((-1.8, 1.8)):
            mesh(f"door_frame_b{i}", "box", (1.2, 0.08, 2.32), (x, D - 0.03, 1.16), mat=dark, parent=r)
            mesh(f"door_b{i}", "box", (1.0, 0.1, 2.2), (x, D - 0.06, 1.1), mat=ndoor, parent=r, bevel=0.01)
            mesh(f"knob_b{i}", "sphere", (0.07, 0.07, 0.07), (x + 0.38, D - 0.13, 1.0), mat=brass, parent=r)
            text(f"num_b{i}", ("4A", "4B")[i], (x, D - 0.12, 1.75), size=0.14, mat=brass, rot=(math.radians(90), 0, 0), parent=r)
            mesh(f"sconce{i}", "box", (0.18, 0.08, 0.26), (x + 0.95, D - 0.06, 1.95),
                 mat=material("sconce", "#ffe2b0", 0.5, emission="#ffe2b0", strength=4.0), parent=r)
        mesh("doormat", "box", (0.9, 0.55, 0.02), (1.8, D - 0.55, 0.01), mat=material("mat", "#5a4a3a", 0.95), parent=r)
        mesh("side_table", "box", (0.7, 0.4, 0.8), (3.4, 4.6, 0.4), mat=wood, parent=r, bevel=0.02)
        mesh("plant_pot", "cyl", (0.3, 0.3, 0.35), (3.4, 4.6, 0.97), mat=material("pot", "#c8b8a0", 0.6), parent=r)
        mesh("plant", "ico", (0.55, 0.55, 0.7), (3.4, 4.6, 1.45), mat=material("leaves", "#2f5a2f", 0.8), parent=r)
        loc.slots.update(table=(3.4, 4.45, 0.8), wall=(0.0, D - 0.03, 1.7), floor=(1.8, D - 0.55, 0.02))
        loc.lamp = (1.8 + 0.95, D - 0.3, 1.95)

    elif t in ("bedroom", "hotel"):
        sheet = material(f"{loc.id}_sheet", "#e6e1d6", 0.85)
        mesh("bed_base", "box", (2.0, 2.2, 0.45), (0, 5.7, 0.225), mat=wood, parent=r, bevel=0.03)
        mesh("mattress", "box", (1.9, 2.1, 0.22), (0, 5.7, 0.56), mat=sheet, parent=r, bevel=0.05)
        mesh("blanket", "box", (1.95, 1.3, 0.06), (0, 5.25, 0.69), mat=accent, parent=r, bevel=0.03)
        mesh("headboard", "box", (2.1, 0.12, 1.1), (0, D - 0.1, 0.75), mat=wood, parent=r, bevel=0.02)
        for x in (-0.5, 0.5):
            mesh("pillow", "box", (0.7, 0.4, 0.16), (x, 6.45, 0.75), mat=sheet, parent=r, bevel=0.07)
        for side in (-1, 1):
            mesh("nightstand", "box", (0.5, 0.45, 0.55), (side * 1.4, 6.4, 0.275), mat=wood, parent=r, bevel=0.02)
            mesh("bed_lamp", "cone", (0.28, 0.28, 0.25), (side * 1.4, 6.4, 0.85), mat=cloth, parent=r)
            mesh("bed_lamp_stem", "cyl", (0.03, 0.03, 0.25), (side * 1.4, 6.4, 0.62), mat=metal, parent=r)
        if t == "bedroom":
            mesh("wardrobe", "box", (1.2, 0.6, 2.2), (-3.3, 4.2, 1.1), mat=wood, parent=r, bevel=0.02)
            mesh("rug", "box", (2.6, 1.6, 0.01), (0, 3.6, 0.005), mat=material(f"{loc.id}_rug", "#6b5a6e", 0.95), parent=r)
            loc.slots.update(table=(1.4, 6.35, 0.56), shelf=(-1.4, 6.35, 0.56), wall=(0, D - 0.03, 2.0))
        else:
            mesh("desk", "box", (1.2, 0.55, 0.05), (-3.2, 3.6, 0.76), mat=wood, parent=r)
            mesh("desk_leg", "box", (1.15, 0.5, 0.74), (-3.2, 3.6, 0.37), mat=dark, parent=r)
            mesh("rack", "box", (0.9, 0.5, 0.45), (2.9, 3.0, 0.225), mat=metal, parent=r)
            mesh("suitcase", "box", (0.75, 0.3, 0.5), (2.9, 3.0, 0.7), mat=material("suitcase", "#2a3a4a", 0.4), parent=r, bevel=0.04)
            mesh("art", "box", (1.0, 0.04, 0.7), (0, D - 0.03, 2.1), mat=material("hotel_art", "#3d5a73", 0.7), parent=r)
            loc.slots.update(table=(-3.2, 3.6, 0.79), shelf=(1.4, 6.35, 0.56), wall=(0, D - 0.03, 2.1))
            loc.chair = (-2.5, 3.6, math.radians(90))
        add_window(loc, (W / 2 - 0.02, 3.4, 1.6), (0, 1.4, 1.3), "right")
        loc.lamp = (1.4, 6.4, 0.85)

    elif t == "stairwell":
        steps = material(f"{loc.id}_steps", "#6a6a66", 0.7)
        for i in range(12):
            mesh(f"step{i}", "box", (1.6, 0.32, 0.18 * (i + 1)), (2.6, 1.2 + i * 0.32, 0.09 * (i + 1)), mat=steps, parent=r)
        mesh("landing", "box", (1.6, 2.0, 2.16), (2.6, 6.0, 1.08), mat=steps, parent=r)
        rail = material("rail", "#2a2a2a", 0.4, 0.8)
        mesh("rail", "box", (0.05, 4.0, 0.05), (1.75, 3.0, 2.1), rot=(math.atan2(2.16, 3.84), 0, 0), mat=rail, parent=r)
        for i in range(0, 12, 2):
            mesh(f"post{i}", "cyl", (0.04, 0.04, 0.95), (1.75, 1.2 + i * 0.32, 0.18 * (i + 1) + 0.47), mat=rail, parent=r)
        mesh("wall_light", "box", (0.4, 0.06, 0.2), (0, D - 0.05, 2.5),
             mat=material("wall_light_m", "#fff0d0", 0.5, emission="#fff0d0", strength=5.0), parent=r)
        mesh("fire_door", "box", (1.0, 0.08, 2.1), (-1.5, D - 0.05, 1.05), mat=material("fire_door", "#7a2a22", 0.5), parent=r)
        loc.slots.update(table=(2.6, 5.4, 2.17), floor=(0.0, 3.0, 0.0), wall=(-1.5, D - 0.1, 1.6))
        loc.lamp = (0, D - 0.3, 2.5)

    elif t in ("street", "exterior"):
        brick = loc.surface("wall", "#4a3a34", 0.9)
        floors = 4 if t == "exterior" else 2
        mesh("facade", "box", (16, 0.4, floors * 3.2), (0, D + 1.2, floors * 1.6), mat=brick, parent=r)
        mesh("sidewalk", "box", (16, 2.4, 0.15), (0, D - 0.2, 0.075), mat=material("sidewalk", "#5a5a58", 0.8), parent=r)
        rnd = random.Random(loc.id)
        lit = material("window_lit", "#ffcf8a", 0.4, emission="#ffcf8a", strength=3.5)
        darkw = material("window_dark", "#0d1420", 0.1)
        for fl in range(floors):
            for i in range(-3, 4):
                if fl == 0 and i == 0:
                    continue
                mesh("win", "box", (1.0, 0.1, 1.3), (i * 2.1, D + 0.98, 1.7 + fl * 3.2),
                     mat=lit if rnd.random() < 0.45 else darkw, parent=r)
        mesh("entrance", "box", (1.4, 0.15, 2.4), (0, D + 0.95, 1.35), mat=material("entrance", "#2a1e18", 0.5), parent=r)
        mesh("entrance_light", "sphere", (0.2, 0.2, 0.2), (0, D + 0.7, 2.85), mat=lit, parent=r)
        for x in (-4.2, 4.2):
            mesh("lamp_post", "cyl", (0.1, 0.1, 4.2), (x, D - 1.0, 2.1), mat=dark, parent=r)
            mesh("lamp_head", "sphere", (0.35, 0.35, 0.22), (x, D - 1.0, 4.2),
                 mat=material("bulb", "#ffd9a0", 0.3, emission="#ffd9a0", strength=8.0), parent=r)
        if t == "street":
            body = material("car_paint", "#5a1a1a", 0.25, 0.6)
            mesh("car_body", "box", (4.2, 1.8, 0.7), (-1.0, 3.6, 0.6), mat=body, parent=r, bevel=0.15)
            mesh("car_cabin", "box", (2.3, 1.6, 0.6), (-1.3, 3.6, 1.2), mat=material("car_glass", "#10161e", 0.05), parent=r, bevel=0.12)
            for x in (-2.4, 0.4):
                for y in (2.75, 4.45):
                    mesh("wheel", "cyl", (0.68, 0.68, 0.3), (x, y, 0.34), rot=(math.radians(90), 0, 0), mat=dark, parent=r)
            mesh("bin", "cyl", (0.6, 0.6, 1.0), (3.2, D - 0.8, 0.65), mat=material("bin", "#2f4a35", 0.6), parent=r)
            loc.slots.update(table=(-0.2, 3.6, 0.96), floor=(1.5, 2.6, 0.0), wall=(2.0, D + 0.95, 1.6))
        else:
            loc.slots.update(table=(0.0, D - 0.6, 0.16), floor=(1.5, 3.0, 0.0), wall=(2.1, D + 0.95, 1.6))
        loc.places.update(door=(0.0, D - 0.6))
        loc.lamp = (4.2, D - 1.0, 4.0)

    if t in ("apartment", "study", "kitchen"):
        spots = {"apartment": ((W / 2 - 0.02, 4.2, 1.7), (0, 1.6, 1.3), "right"),
                 "study": ((W / 2 - 0.02, 3.0, 1.7), (0, 1.3, 1.2), "right"),
                 "kitchen": ((W / 2 - 0.02, 3.6, 1.7), (0, 1.4, 1.1), "right")}
        add_window(loc, *spots[t])

    if not hasattr(loc, "lamp"):
        loc.lamp = (0, 4, 2.8)
    add_features(loc)


# ----------------------------------------------------------------- the world outside

_CITY_IMG = {}


def city_image():
    """A night skyline with lit windows, drawn once with numpy."""
    if "img" in _CITY_IMG:
        return _CITY_IMG["img"]
    import numpy as np
    w, h = 512, 384
    px = np.zeros((h, w, 4), dtype=np.float32)
    yy = np.linspace(0, 1, h)[:, None]
    px[..., 0] = 0.015 + 0.05 * yy
    px[..., 1] = 0.02 + 0.06 * yy
    px[..., 2] = 0.05 + 0.12 * yy
    px[..., 3] = 1
    rng = np.random.default_rng(3)
    x = 0
    while x < w:
        bw = int(rng.integers(30, 80))
        bh = int(rng.integers(90, 300))
        shade = rng.uniform(0.02, 0.05)
        px[:bh, x:x + bw, :3] = shade
        for wy in range(8, bh - 10, 16):
            for wx in range(x + 5, x + bw - 8, 12):
                if rng.random() < 0.35:
                    c = (1.0, 0.75, 0.4) if rng.random() < 0.8 else (0.6, 0.8, 1.0)
                    px[wy:wy + 7, wx:wx + 5, :3] = c
        x += bw + int(rng.integers(0, 12))
    img = bpy.data.images.new("city_night", w, h, float_buffer=False)
    img.pixels = px.ravel()
    img.pack()
    _CITY_IMG["img"] = img
    return img


def add_window(loc, pos, size, wall):
    """A window with the night city outside it (and room for rain and police lights)."""
    r = loc.root
    frame = material("window_frame", "#e8e4dc", 0.5)
    px, py, pz = pos
    sw, sd, sh = (0.06, size[1], size[2]) if wall == "right" else (size[0], 0.06, size[2])
    mesh("window_frame", "box", (0.05, sd + 0.12, sh + 0.12) if wall == "right" else (sw + 0.12, 0.05, sh + 0.12),
         (px + 0.02, py, pz) if wall == "right" else (px, py + 0.02, pz), mat=frame, parent=r)
    m = bpy.data.materials.new(f"{loc.id}_outside")
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = city_image()
    gen = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    nt.links.new(gen.outputs["Generated"], sep.inputs[0])
    nt.links.new(sep.outputs["Y" if wall == "right" else "X"], comb.inputs["X"])
    nt.links.new(sep.outputs["Z"], comb.inputs["Y"])
    nt.links.new(comb.outputs[0], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    em = _input(bsdf, "Emission Color", "Emission")
    if em:
        nt.links.new(tex.outputs["Color"], em)
    es = _input(bsdf, "Emission Strength")
    if es:
        es.default_value = 1.6
    loc.outside_mat = m
    mesh("window_view", "box", (0.07, sd, sh) if wall == "right" else (sw, 0.07, sh),
         (px - 0.005 if wall == "right" else px, py if wall == "right" else py - 0.005, pz), mat=m, parent=r)
    loc.window = (Vector(pos), wall)
    # cross bars of the frame
    if wall == "right":
        mesh("window_bar_v", "box", (0.09, 0.04, sh), (px - 0.01, py, pz), mat=frame, parent=r)
        mesh("window_bar_h", "box", (0.09, sd, 0.04), (px - 0.01, py, pz), mat=frame, parent=r)
    else:
        mesh("window_bar_v", "box", (0.04, 0.09, sh), (px, py - 0.01, pz), mat=frame, parent=r)
        mesh("window_bar_h", "box", (sw, 0.09, 0.04), (px, py - 0.01, pz), mat=frame, parent=r)
    loc.feature("window", (px - 0.05 if wall == "right" else px, py if wall == "right" else py - 0.05, pz), 0.8,
                (-1, 0, 0) if wall == "right" else (0, -1, 0))


def add_weather(loc, total):
    """Rain streaks (outdoors across the set, indoors on the window) that fall all video long."""
    if loc.weather not in ("rain", "storm"):
        return
    m = bpy.data.materials.new(f"rain_{loc.id}")
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(n)
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None) or nt.nodes.new("ShaderNodeOutputMaterial")
    coord = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (90, 90, 1.6)     # thin in x/y, long in z: falling streaks
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 4.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.74
    ramp.color_ramp.elements[1].position = 0.8
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    emi = nt.nodes.new("ShaderNodeEmission")
    emi.inputs["Color"].default_value = (0.75, 0.82, 0.95, 1)
    emi.inputs["Strength"].default_value = 0.45
    mix = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(coord.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], noise.inputs["Vector"])
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], mix.inputs[0])
    nt.links.new(tr.outputs[0], mix.inputs[1])
    nt.links.new(emi.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs[0])
    try:
        m.surface_render_method = "BLENDED"
    except Exception:
        try:
            m.blend_method = "BLEND"
        except Exception:
            pass
    # streaks fall: scroll the texture downward over the whole video
    set_interp("LINEAR")
    mp.inputs["Location"].default_value = (0, 0, 0)
    mp.inputs["Location"].keyframe_insert("default_value", index=2, frame=1)
    mp.inputs["Location"].default_value = (0, 0, total / FPS * 9.0)
    mp.inputs["Location"].keyframe_insert("default_value", index=2, frame=total)
    set_interp("BEZIER")
    if loc.type in OUTDOOR:
        for i, y in enumerate((2.0, 5.0)):
            o = mesh(f"rain_sheet{i}", "box", (W + 6, 0.01, 6), (0, y, 3), mat=m, parent=loc.root)
            o.visible_shadow = False
    elif getattr(loc, "window", None):
        p, wall = loc.window
        o = mesh("rain_window", "box", (0.01, 1.7, 1.4) if wall == "right" else (1.9, 0.01, 1.4),
                 (p.x - 0.04, p.y, p.z) if wall == "right" else (p.x, p.y - 0.04, p.z), mat=m, parent=loc.root)
        o.visible_shadow = False


def outside_light(loc, name, color):
    """A light just outside the window (or over the street) for police lights and lightning."""
    if loc.type in OUTDOOR:
        pos = (0, 0.5, 3.5)
    elif getattr(loc, "window", None):
        p, wall = loc.window
        pos = (p.x + 0.8, p.y, p.z + 0.3) if wall == "right" else (p.x, p.y + 0.8, p.z + 0.3)
    else:
        pos = (-W / 2 + 0.6, 2.4, 2.4)   # through the door
    o = light(name, "POINT", pos, 0, color, 0.3, parent=None)
    o.parent = loc.root
    return o


GLOW_FIXTURES = ("ceiling_light", "sconce", "wall_light_m", "bulb")


def shot_lights(loc, mode, f0, f1, rng):
    """Flicker: the set's lights stutter. Blackout: the power dies a third of the way in."""
    lights = _LIGHTS_BY_ROOT.get(loc.root.name, [])
    if mode not in ("flicker", "blackout") or not lights:
        return
    # glowing fixtures (ceiling panel, sconces) follow the lights
    cut = f0 + int((f1 - f0) * 0.33)
    for mname in GLOW_FIXTURES:
        for m in [m for m in bpy.data.materials if m.name.split(".")[0] == mname]:
            es = _input(m.node_tree.nodes.get("Principled BSDF"), "Emission Strength") if m.node_tree else None
            if not es:
                continue
            base = es.default_value
            seq = [(max(1, f0 - 1), base)]
            if mode == "flicker":
                fr = f0
                r2 = random.Random(f"{mname}-{f0}")
                while fr < f1:
                    seq.append((fr, base * r2.choice((1.0, 1.0, 0.1, 0.5, 0.0))))
                    fr += r2.randint(2, 5)
            else:
                seq += [(cut - 3, base), (cut - 2, base * 0.1), (cut - 1, base), (cut, 0.0)]
            seq.append((f1 + 1, base))
            set_interp("CONSTANT")
            for fr, v in seq:
                es.default_value = v
                es.keyframe_insert("default_value", frame=fr)
            set_interp("BEZIER")
            force_constant(m.node_tree)
            es.default_value = base
    for o, base in lights:
        if o.name.startswith(("police", "lightning", "alarm")):
            continue
        d = o.data
        d.energy = base
        key(d, "energy", max(1, f0 - 1), constant=True)
        if mode == "flicker":
            fr = f0
            while fr < f1:
                d.energy = base * rng.choice((1.0, 1.0, 0.15, 0.6, 0.05, 1.0))
                key(d, "energy", fr, constant=True)
                fr += rng.randint(2, 5)
        else:
            cut = f0 + int((f1 - f0) * 0.33)
            d.energy = base
            key(d, "energy", cut - 3, constant=True)
            d.energy = base * 0.1
            key(d, "energy", cut - 2, constant=True)
            d.energy = base
            key(d, "energy", cut - 1, constant=True)
            d.energy = base * 0.02
            key(d, "energy", cut, constant=True)
        d.energy = base
        key(d, "energy", f1 + 1, constant=True)


FEATURE_SPOTS = {
    "apartment": {"sofa": ((0, 6.3, 0.6), 1.3, (0, -1, 0)),
                  "table": ((0, 4.6, 0.45), 0.6, (0, -1, 0))},
    "office": {"desk": ((0, 5.3, 0.8), 0.9, (0, -1, 0)), "window": ((-1.8, D - 0.05, 1.8), 0.9, (0, -1, 0)),
               "cabinet": ((3.2, 6.3, 0.9), 0.7, (0, -1, 0))},
    "museum": {"pedestal": ((0, 5.2, 1.2), 0.5, (0, -1, 0)), "painting": ((0, D - 0.05, 2.0), 0.9, (0, -1, 0)),
               "bench": ((0, 2.2, 0.4), 0.8, (0, -1, 0))},
    "alley": {"dumpster": ((2.9, 4.6, 0.9), 0.9, (0, -1, 0)), "streetlamp": ((-2.7, 5.6, 3.0), 0.6, (0, -1, 0)),
              "puddle": ((0.4, 3.0, 0.02), 0.8, (0, -1, 0))},
    "study": {"bookshelf": ((-1.5, D - 0.4, 1.3), 1.2, (0, -1, 0)), "fireplace": ((2.2, D - 0.5, 0.6), 0.8, (0, -1, 0)),
              "desk": ((0.3, 4.6, 0.8), 0.9, (0, -1, 0)), "armchair": ((-2.6, 3.4, 0.5), 0.8, (0, -1, 0))},
    "vault": {"vault_door": ((0, D - 0.3, 1.5), 1.3, (0, -1, 0)), "table": ((0, 4.2, 0.95), 0.7, (0, -1, 0))},
    "kitchen": {"fridge": ((-3.3, D - 0.8, 1.1), 1.0, (0, -1, 0)), "counter": ((1.0, D - 0.4, 0.95), 0.8, (0, -1, 0)),
                "table": ((0.5, 4.0, 0.92), 0.8, (0, -1, 0))},
    "hallway": {"neighbor_door": ((1.8, D - 0.1, 1.1), 0.9, (0, -1, 0)), "doormat": ((1.8, D - 0.55, 0.03), 0.5, (0, -1, 0)),
                "wall_light": ((2.75, D - 0.1, 1.95), 0.4, (0, -1, 0))},
    "bedroom": {"bed": ((0, 5.6, 0.7), 1.3, (0, -1, 0)), "nightstand": ((1.4, 6.4, 0.6), 0.5, (0, -1, 0)),
                "wardrobe": ((-3.3, 4.2, 1.2), 1.0, (1, 0, 0))},
    "hotel": {"bed": ((0, 5.6, 0.7), 1.3, (0, -1, 0)), "desk": ((-3.2, 3.6, 0.8), 0.7, (1, 0, 0)),
              "luggage": ((2.9, 3.0, 0.7), 0.6, (0, -1, 0))},
    "street": {"streetlamp": ((4.2, D - 1.0, 4.0), 0.6, (0, -1, 0)), "car": ((-1.0, 3.6, 0.9), 1.6, (0, -1, 0)),
               "building_door": ((0, D + 0.9, 1.3), 1.0, (0, -1, 0)), "window": ((2.1, D + 0.9, 1.7), 0.8, (0, -1, 0))},
    "stairwell": {"stairs": ((2.6, 3.0, 1.0), 1.4, (-1, -0.4, 0)), "railing": ((1.75, 3.0, 1.6), 0.8, (-1, 0, 0)),
                  "wall_light": ((0, D - 0.1, 2.5), 0.4, (0, -1, 0))},
    "exterior": {"building": ((0, D + 1.0, 4.5), 4.0, (0, -1, 0)), "building_door": ((0, D + 0.9, 1.3), 1.0, (0, -1, 0)),
                 "window": ((2.1, D + 0.9, 4.9), 0.8, (0, -1, 0)), "streetlamp": ((4.2, D - 1.0, 4.0), 0.6, (0, -1, 0))},
}


def add_features(loc):
    for name, (pos, size, normal) in FEATURE_SPOTS.get(loc.type, {}).items():
        loc.feature(name, pos, size, normal)
    if hasattr(loc, "lamp") and loc.type not in ("alley", "lineup", "street", "exterior"):
        loc.feature("lamp", loc.lamp, 0.5, (0, -1, 0))


_LIGHTS_BY_ROOT = {}


def light(name, kind, loc, energy, color=(1, 1, 1), size=1.0, rot=(0, 0, 0), parent=None):
    ld = bpy.data.lights.new(name, kind)
    ld.energy = energy
    ld.color = color
    if kind == "AREA":
        ld.size = size
    elif kind in ("POINT", "SPOT"):
        ld.shadow_soft_size = size
    o = bpy.data.objects.new(name, ld)
    collection().objects.link(o)
    o.location = loc
    o.rotation_euler = rot
    if parent:
        o.parent = parent
        _LIGHTS_BY_ROOT.setdefault(parent.name, []).append((o, energy))
    return o


def light_set(loc):
    mood = (loc.mood or "night").lower()
    r = loc.root
    warm = (1.0, 0.82, 0.62)
    cool = (0.62, 0.74, 1.0)
    if mood == "day":
        light("key", "AREA", (2.5, -1.5, 4.5), 900, (1, 0.97, 0.92), 5, (math.radians(55), 0, math.radians(25)), r)
        light("fill", "AREA", (-3, 1, 3), 300, cool, 4, (math.radians(70), 0, math.radians(-60)), r)
        light("top", "AREA", (0, 4, 3.1), 400, (1, 1, 1), 5, parent=r)
    elif mood == "noir":
        light("key", "SPOT", (-3.2, 1.0, 3.0), 2200, warm, 0.1, (math.radians(60), 0, math.radians(-50)), r).data.spot_size = math.radians(55)
        light("fill", "AREA", (3, -2, 3), 60, cool, 4, (math.radians(60), 0, math.radians(40)), r)
    else:  # night / tense / alarm
        light("key", "AREA", (2.5, -1.5, 4.0), 650, cool, 4, (math.radians(55), 0, math.radians(25)), r)
        light("rim", "AREA", (-2.5, 6.5, 3.0), 350, cool, 3, (math.radians(-60), 0, math.radians(200)), r)
        light("practical", "POINT", loc.lamp, 160, warm, 0.2, parent=r)
        light("bounce", "AREA", (0, 3.5, 3.1), 120, (0.8, 0.85, 1.0), 6, parent=r)
    if mood == "alarm":
        red = light("alarm", "POINT", (0, 5.5, 2.9), 0, (1, 0.1, 0.08), 0.3, parent=r)
        return red
    return None


# ----------------------------------------------------------------- atmosphere

FOG = {"day": 0.002, "night": 0.009, "noir": 0.014, "alarm": 0.012}


def add_fog(loc, strength=1.0):
    density = FOG.get(loc.mood, 0.015) * strength
    if density <= 0:
        return
    m = bpy.data.materials.new(f"fog_{loc.id}")
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(n)
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    vol = nt.nodes.new("ShaderNodeVolumePrincipled")
    vol.inputs["Density"].default_value = density
    inp = _input(vol, "Anisotropy")
    if inp:
        inp.default_value = 0.35   # light scatters forward: visible beams
    nt.links.new(vol.outputs[0], out.inputs["Volume"])
    # reaches well past every camera position, so the fog's edge is never in shot
    o = mesh(f"fog_{loc.id}", "box", (W + 8, D + 12, H + 4), (0, D / 2 - 3, (H + 4) / 2 - 0.05), mat=m, parent=loc.root)
    o.display_type = "WIRE"
    o.visible_shadow = False


WORLD_STRENGTH = {"day": 0.6, "night": 0.09, "noir": 0.05, "alarm": 0.05}


def setup_world(scene, plan, mood):
    """Dark backdrop for the camera; the HDRI (if any) only lights and reflects."""
    world = bpy.data.worlds.new("World")
    scene.world = world
    try:
        world.use_nodes = True
    except Exception:
        pass
    nt = world.node_tree
    for n in list(nt.nodes):
        if n.type != "OUTPUT_WORLD":
            nt.nodes.remove(n)
    out = next((n for n in nt.nodes if n.type == "OUTPUT_WORLD"), None) or nt.nodes.new("ShaderNodeOutputWorld")
    dark = nt.nodes.new("ShaderNodeBackground")
    dark.inputs["Color"].default_value = (0.008, 0.009, 0.012, 1)
    dark.inputs["Strength"].default_value = 1.0
    hdri = plan.get("hdri")
    if hdri and os.path.exists(hdri):
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = _image(hdri)
        bg = nt.nodes.new("ShaderNodeBackground")
        bg.inputs["Strength"].default_value = WORLD_STRENGTH.get(mood, 0.15)
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
        lp = nt.nodes.new("ShaderNodeLightPath")
        mix = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(lp.outputs["Is Camera Ray"], mix.inputs[0])
        nt.links.new(bg.outputs[0], mix.inputs[1])
        nt.links.new(dark.outputs[0], mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs[0])
    else:
        dark.inputs["Color"].default_value = (0.01, 0.011, 0.014, 1)
        nt.links.new(dark.outputs[0], out.inputs[0])


def setup_glow(scene, strength=0.5):
    """Soft bloom on lamps, screens, the alarm light and clue outlines (Blender compositor)."""
    try:
        ng = bpy.data.node_groups.new("ReelStudioGlow", "CompositorNodeTree")
        rl = ng.nodes.new("CompositorNodeRLayers")
        gl = ng.nodes.new("CompositorNodeGlare")
        for v in ("Bloom", "BLOOM", "Fog Glow", "FOG_GLOW"):
            try:
                gl.inputs["Type"].default_value = v
                break
            except Exception:
                continue
        for name, val in (("Threshold", 0.9), ("Strength", strength), ("Size", 0.6), ("Quality", "Medium")):
            try:
                gl.inputs[name].default_value = val
            except Exception:
                pass
        out = ng.nodes.new("NodeGroupOutput")
        ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        ng.links.new(rl.outputs["Image"], gl.inputs["Image"])
        ng.links.new(gl.outputs[0], out.inputs[0])
        scene.compositing_node_group = ng
        try:
            scene.render.use_compositing = True
        except Exception:
            pass
    except Exception as e:
        warn(f"Glow skipped: {e}")


# ----------------------------------------------------------------- the user's own sets (.blend)

def _anchor_name(name):
    return name.lower().split(".")[0]


def load_user_set(loc, path):
    """Append a whole set the user dressed (e.g. with BlenderKit). Named empties mark the spots:
    place_left / place_center / ..., slot_table / slot_wall / ..., chair, lamp, door.
    Returns True if the set brings its own lights."""
    try:
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.objects = list(src.objects)
    except Exception as e:
        warn(f"Could not open set {path}: {e}")
        return None
    objs = [o for o in dst.objects if o is not None and o.type != "CAMERA"]
    for o in objs:
        collection().objects.link(o)
    for o in objs:
        if o.parent is None:
            o.parent = loc.root
    bpy.context.view_layer.update()
    has_lights = False
    for o in objs:
        if o.type == "LIGHT":
            has_lights = True
        if o.type != "EMPTY":
            continue
        n = _anchor_name(o.name)
        local = o.matrix_world.translation - loc.origin
        if n.startswith("place_"):
            loc.places[n[6:]] = (local.x, local.y)
        elif n.startswith("slot_"):
            loc.slots[n[5:]] = (local.x, local.y, local.z)
        elif n == "chair":
            loc.chair = (local.x, local.y, o.matrix_world.to_euler().z)
        elif n == "lamp":
            loc.lamp = (local.x, local.y, local.z)
        elif n == "door":
            loc.places["door"] = (local.x, local.y)
            loc.feature("door", (local.x, local.y, 1.05), 0.5, (0, -1, 0))
        elif n.startswith("feature_"):
            loc.feature(n[8:], (local.x, local.y, local.z), 0.6, (0, -1, 0))
    loc.slots.setdefault("floor", (0.9, 2.6, 0.0))
    if "table" not in loc.slots:
        loc.slots["table"] = (0.0, 4.5, 0.0)
    if not hasattr(loc, "lamp"):
        loc.lamp = (0, 4, 2.8)
    loc.custom = True
    return has_lights


def make_templates(out_dir):
    """One starter .blend per set type, with the named spots the story builder looks for."""
    os.makedirs(out_dir, exist_ok=True)
    made = []
    for t in [x for x in LOCATION_TYPES if x != "lineup"]:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        _MATS.clear()      # the reset deletes materials/images: drop cached references
        _IMAGES.clear()
        scene = bpy.context.scene
        scene.render.resolution_x, scene.render.resolution_y = 1080, 1920
        setup_world(scene, {}, "night")
        L = Location("set", t, "night", (0, 0, 0))
        build_set(L)
        light_set(L)
        for name, (x, y) in PLACES.items():
            e = empty(f"place_{name}", (x, y, 0), L.root)
            e.empty_display_type = "SINGLE_ARROW"
            e.empty_display_size = 0.6
        for name, (x, y, z) in L.slots.items():
            e = empty(f"slot_{name}", (x, y, z), L.root)
            e.empty_display_type = "CUBE"
            e.empty_display_size = 0.08
        if L.chair:
            e = empty("chair", (L.chair[0], L.chair[1], 0), L.root)
            e.rotation_euler = (0, 0, L.chair[2])
            e.empty_display_type = "SINGLE_ARROW"
        empty("lamp", L.lamp, L.root).empty_display_type = "SPHERE"
        cam, target = make_camera("PREVIEW_CAM (how stories see the set)", 18)
        cam.location = (1.2, -3.0, 2.4)
        target.location = (0, 4.0, 1.0)
        scene.camera = cam
        note = text("README_note", "Dress this set (BlenderKit etc), keep the named empties,\n"
                    "then save as  sets/" + t + ".blend  in your assets folder", (0, -0.5, 0.02), size=0.18,
                    rot=(0, 0, 0))
        note.hide_render = True
        path = os.path.join(out_dir, f"{t}.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path, compress=True)
        made.append(path)
        progress("templates", len(made) / 7 * 100, f"Template {t} saved")
    return made


# ----------------------------------------------------------------- props

PROP_SIZES = {
    "key": 0.14, "phone": 0.2, "letter": 0.3, "glass": 0.18, "wine_glass": 0.19, "cup": 0.14, "bottle": 0.38,
    "watch": 0.12, "ring": 0.07, "jewel": 0.16, "necklace": 0.25, "painting": 0.9, "bag": 0.5,
    "briefcase": 0.5, "safe": 0.6, "candlestick": 0.4, "laptop": 0.4, "photo": 0.25,
    "footprints": 1.6, "chalk_outline": 1.9, "book": 0.28, "glove": 0.24, "umbrella": 0.95,
    "flashlight": 0.28, "receipt": 0.18, "clock": 0.35, "vase": 0.4, "keycard": 0.1,
}
PROP_TYPES = list(PROP_SIZES)
SCALE_UP = 1.5   # props are a little bigger than life so they read on a phone screen


def lathe(name, profile, mat, parent, loc=(0, 0, 0), segments=32, smooth=True):
    """Spin a (radius, height) profile around Z: glasses, bottles, cups."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    rings = []
    for r, z in profile:
        ring = []
        for i in range(segments):
            a = 2 * math.pi * i / segments
            ring.append(bm.verts.new((r * math.cos(a), r * math.sin(a), z)))
        rings.append(ring)
    for k in range(len(rings) - 1):
        for i in range(segments):
            j = (i + 1) % segments
            try:
                bm.faces.new((rings[k][i], rings[k][j], rings[k + 1][j], rings[k + 1][i]))
            except ValueError:
                pass
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    if smooth:
        for p in me.polygons:
            p.use_smooth = True
    o = bpy.data.objects.new(name, me)
    collection().objects.link(o)
    o.location = loc
    o.parent = parent
    me.materials.append(mat)
    return o


def build_prop(ptype, name, parent):
    """Builds a prop centred on its parent, sitting on z=0. Returns the root empty."""
    root = empty(name, parent=parent)
    k = SCALE_UP
    t = ptype
    gold = material("gold", "#c9a14a", 0.25, 1.0)
    steel = material("steel", "#8d9096", 0.3, 1.0)
    black = material("plastic_black", "#151517", 0.35)
    paper = material("paper", "#ece6d8", 0.8)
    m = lambda *a, **kw: mesh(*a, parent=root, **kw)
    if t == "key":
        m("ring", "torus", (0.05 * k, 0.05 * k, 0.06 * k), (-0.05 * k, 0, 0.006 * k), mat=gold)
        m("shaft", "box", (0.09 * k, 0.012 * k, 0.008 * k), (0.02 * k, 0, 0.005 * k), mat=gold)
        m("bit", "box", (0.015 * k, 0.025 * k, 0.008 * k), (0.06 * k, -0.015 * k, 0.005 * k), mat=gold)
    elif t == "keycard":
        m("card", "box", (0.085 * k, 0.054 * k, 0.003 * k), (0, 0, 0.002 * k), mat=material("card", "#e8e4dc", 0.4))
        m("stripe", "box", (0.085 * k, 0.012 * k, 0.004 * k), (0, 0.015 * k, 0.002 * k), mat=black)
    elif t == "phone":
        m("body", "box", (0.075 * k, 0.155 * k, 0.009 * k), (0, 0, 0.005 * k), mat=black, bevel=0.004)
        m("screen", "box", (0.068 * k, 0.145 * k, 0.002 * k), (0, 0, 0.0095 * k),
          mat=material("screen", "#0d1a26", 0.1, emission="#5aa0ff", strength=1.5))
    elif t in ("letter", "receipt", "photo"):
        w, d = {"letter": (0.21, 0.15), "receipt": (0.07, 0.18), "photo": (0.15, 0.1)}[t]
        o = m("paper", "box", (w * k, d * k, 0.002), (0, 0, 0.001), rot=(0, 0, math.radians(12)),
              mat=paper if t != "photo" else material("photo", "#3a4a5a", 0.3))
        if t == "letter":
            for i in range(5):
                m("line", "box", (0.15 * k, 0.003 * k, 0.0005), (0, (0.05 - i * 0.022) * k, 0.0025), rot=(0, 0, math.radians(12)), mat=black)
    elif t in ("glass", "wine_glass"):
        glassm = material("glass_clear", "#dfeef2", 0.03, transmission=0.9)
        prof = [(0, 0), (0.036, 0), (0.037, 0.004), (0.008, 0.012), (0.005, 0.03), (0.005, 0.075),
                (0.014, 0.088), (0.036, 0.11), (0.043, 0.14), (0.041, 0.17), (0.039, 0.19), (0.037, 0.19),
                (0.039, 0.168), (0.04, 0.14), (0.033, 0.112), (0.012, 0.092), (0, 0.09)]
        lathe("wine_glass", [(r * k, z * k) for r, z in prof], glassm, root)
        wine = [(0, 0.093), (0.012, 0.094), (0.031, 0.112), (0.037, 0.13), (0, 0.13)]
        lathe("wine", [(r * k, z * k) for r, z in wine], material("wine", "#4a0a14", 0.15), root)
    elif t in ("cup", "bottle", "vase"):
        if t == "bottle":
            bm_ = material("bottle_glass", "#1d3d22", 0.08, transmission=0.6)
            prof = [(0, 0), (0.037, 0), (0.038, 0.01), (0.038, 0.2), (0.033, 0.235), (0.016, 0.265),
                    (0.014, 0.31), (0.016, 0.315), (0.016, 0.325), (0, 0.325)]
            lathe("bottle", [(r * k, z * k) for r, z in prof], bm_, root)
            m("label", "cyl", (0.078 * k, 0.078 * k, 0.07 * k), (0, 0, 0.12 * k), mat=material("label", "#e9dfc6", 0.7))
            m("cap", "cyl", (0.034 * k, 0.034 * k, 0.03 * k), (0, 0, 0.32 * k), mat=material("foil", "#6b1220", 0.3, 0.6))
            return root
        if t == "cup":
            cer = material("ceramic", "#e8e4dc", 0.3)
            prof = [(0, 0), (0.03, 0), (0.035, 0.005), (0.042, 0.08), (0.044, 0.09), (0.04, 0.09), (0.037, 0.012), (0, 0.012)]
            lathe("cup", [(r * k, z * k) for r, z in prof], cer, root)
            m("handle", "torus", (0.04 * k, 0.04 * k, 0.05 * k), (0.047 * k, 0, 0.05 * k), rot=(math.radians(90), 0, 0), mat=cer)
            return root
        if t == "glass":
            m("glass", "cyl", (0.07 * k, 0.07 * k, 0.12 * k), (0, 0, 0.06 * k), mat=material("glass", "#cfe3ea", 0.05, transmission=0.95))
            m("liquid", "cyl", (0.06 * k, 0.06 * k, 0.05 * k), (0, 0, 0.03 * k), mat=material("wine", "#5a0f1a", 0.1))
        elif t == "cup":
            m("cup", "cyl", (0.08 * k, 0.08 * k, 0.09 * k), (0, 0, 0.045 * k), mat=material("ceramic", "#e8e4dc", 0.3))
            m("handle", "torus", (0.04 * k, 0.04 * k, 0.05 * k), (0.045 * k, 0, 0.05 * k), rot=(math.radians(90), 0, 0), mat=material("ceramic", "#e8e4dc", 0.3))
        elif t == "bottle":
            m("bottle", "cyl", (0.08 * k, 0.08 * k, 0.24 * k), (0, 0, 0.12 * k), mat=material("bottle", "#1f4a2a", 0.1, transmission=0.5))
            m("neck", "cyl", (0.03 * k, 0.03 * k, 0.1 * k), (0, 0, 0.29 * k), mat=material("bottle", "#1f4a2a", 0.1, transmission=0.5))
        else:
            m("vase", "sphere", (0.22 * k, 0.22 * k, 0.3 * k), (0, 0, 0.15 * k), mat=material("porcelain", "#dfe6ee", 0.2))
            m("neck", "cyl", (0.09 * k, 0.09 * k, 0.12 * k), (0, 0, 0.32 * k), mat=material("porcelain", "#dfe6ee", 0.2))
    elif t == "watch":
        m("face", "cyl", (0.045 * k, 0.045 * k, 0.012 * k), (0, 0, 0.01 * k), mat=gold)
        m("glass", "cyl", (0.038 * k, 0.038 * k, 0.003 * k), (0, 0, 0.017 * k), mat=paper)
        m("strap", "box", (0.025 * k, 0.2 * k, 0.004 * k), (0, 0, 0.003 * k), mat=material("leather", "#3a2418", 0.6))
    elif t in ("ring", "necklace"):
        if t == "ring":
            m("band", "torus", (0.025 * k, 0.025 * k, 0.03 * k), (0, 0, 0.004 * k), mat=gold)
            m("stone", "ico", (0.018 * k, 0.018 * k, 0.018 * k), (0.022 * k, 0, 0.012 * k), mat=material("diamond", "#dff3ff", 0.0, transmission=0.9))
        else:
            m("chain", "torus", (0.16 * k, 0.2 * k, 0.03 * k), (0, 0, 0.004 * k), mat=gold)
            m("pendant", "ico", (0.04 * k, 0.04 * k, 0.04 * k), (0, -0.1 * k, 0.015 * k), mat=material("ruby", "#b0102a", 0.05, emission="#b0102a", strength=0.4))
    elif t == "jewel":
        m("gem", "ico", (0.12 * k, 0.12 * k, 0.1 * k), (0, 0, 0.06 * k), mat=material("sapphire", "#1f4fd0", 0.02, emission="#1f4fd0", strength=0.6))
        m("cushion", "box", (0.18 * k, 0.18 * k, 0.03 * k), (0, 0, 0.015 * k), mat=material("velvet", "#7a1f25", 0.9), bevel=0.01)
    elif t == "painting":
        m("frame", "box", (0.7 * k, 0.05, 0.5 * k), (0, 0, 0.25 * k), mat=gold)
        m("canvas", "box", (0.6 * k, 0.055, 0.4 * k), (0, 0, 0.25 * k), mat=material("canvas_art", "#3d5a73", 0.8))
    elif t in ("bag", "briefcase"):
        m("body", "box", (0.4 * k, 0.12 * k, 0.3 * k), (0, 0, 0.15 * k), mat=material("leather", "#3a2418", 0.6), bevel=0.02)
        m("handle", "torus", (0.08 * k, 0.08 * k, 0.1 * k), (0, 0, 0.31 * k), rot=(math.radians(90), 0, 0), mat=black)
        if t == "briefcase":
            m("lock", "box", (0.04 * k, 0.01, 0.02 * k), (0, -0.065 * k, 0.26 * k), mat=gold)
    elif t == "safe":
        m("body", "box", (0.5 * k, 0.5 * k, 0.5 * k), (0, 0, 0.25 * k), mat=material("safe", "#2e3136", 0.4, 0.7), bevel=0.01)
        m("dial", "cyl", (0.1 * k, 0.1 * k, 0.02 * k), (0, -0.26 * k, 0.28 * k), rot=(math.radians(90), 0, 0), mat=steel)
        m("handle", "box", (0.12 * k, 0.03 * k, 0.02 * k), (0.12 * k, -0.26 * k, 0.2 * k), mat=steel)
    elif t == "candlestick":
        m("base", "cyl", (0.1 * k, 0.1 * k, 0.02 * k), (0, 0, 0.01 * k), mat=gold)
        m("stem", "cyl", (0.03 * k, 0.03 * k, 0.22 * k), (0, 0, 0.13 * k), mat=gold)
        m("candle", "cyl", (0.025 * k, 0.025 * k, 0.1 * k), (0, 0, 0.29 * k), mat=material("wax", "#efe8d6", 0.6))
        m("flame", "sphere", (0.015 * k, 0.015 * k, 0.03 * k), (0, 0, 0.355 * k), mat=material("flame", "#ffb347", 0.5, emission="#ffb347", strength=12))
    elif t == "laptop":
        m("base", "box", (0.32 * k, 0.22 * k, 0.015 * k), (0, 0, 0.008 * k), mat=steel, bevel=0.003)
        m("lid", "box", (0.32 * k, 0.01 * k, 0.21 * k), (0, 0.11 * k, 0.11 * k), rot=(math.radians(-12), 0, 0), mat=steel)
        m("screen", "box", (0.29 * k, 0.012 * k, 0.18 * k), (0, 0.104 * k, 0.11 * k), rot=(math.radians(-12), 0, 0),
          mat=material("screen", "#0d1a26", 0.1, emission="#5aa0ff", strength=1.5))
    elif t == "book":
        m("book", "box", (0.16 * k, 0.24 * k, 0.04 * k), (0, 0, 0.02 * k), mat=material("cover", "#7a2e2a", 0.6), bevel=0.002)
    elif t == "glove":
        lm = material("glove", "#151517", 0.5)
        m("palm", "box", (0.09 * k, 0.11 * k, 0.025 * k), (0, 0, 0.012 * k), mat=lm, bevel=0.01)
        for i in range(4):
            m("finger", "box", (0.018 * k, 0.07 * k, 0.018 * k), ((-0.03 + i * 0.02) * k, 0.085 * k, 0.01 * k), mat=lm, bevel=0.005)
    elif t == "umbrella":
        m("shaft", "cyl", (0.025 * k, 0.025 * k, 0.9 * k), (0, 0, 0.02 * k), rot=(math.radians(90), 0, 0), mat=black)
        m("canopy", "cone", (0.14 * k, 0.14 * k, 0.55 * k), (0, 0.05 * k, 0.07 * k), rot=(math.radians(-90), 0, 0), mat=black)
    elif t == "flashlight":
        m("body", "cyl", (0.04 * k, 0.04 * k, 0.24 * k), (0, 0, 0.02 * k), rot=(0, math.radians(90), 0), mat=black)
        m("lens", "cyl", (0.05 * k, 0.05 * k, 0.02 * k), (0.12 * k, 0, 0.025 * k), rot=(0, math.radians(90), 0),
          mat=material("lens", "#fff6dd", 0.1, emission="#fff6dd", strength=4))
    elif t == "clock":
        m("clock", "cyl", (0.35 * k, 0.35 * k, 0.04 * k), (0, 0, 0.175 * k), rot=(math.radians(90), 0, 0), mat=paper)
        m("rim", "torus", (0.36 * k, 0.36 * k, 0.3 * k), (0, 0, 0.175 * k), rot=(math.radians(90), 0, 0), mat=black)
        m("hand_h", "box", (0.012 * k, 0.01, 0.09 * k), (0.02 * k, -0.03 * k, 0.21 * k), rot=(0, math.radians(-40), 0), mat=black)
        m("hand_m", "box", (0.008 * k, 0.01, 0.13 * k), (0, -0.031 * k, 0.175 * k), rot=(0, math.radians(100), 0), mat=black)
    elif t == "footprints":
        mud = material("mud", "#24170f", 0.9)
        for i in range(6):
            side = 1 if i % 2 else -1
            m("print", "cyl", (0.11, 0.27, 0.003), (side * 0.1, i * 0.32 - 0.8, 0.002), mat=mud)
    elif t == "chalk_outline":
        chalk = material("chalk", "#f2f0ea", 0.9, emission="#f2f0ea", strength=0.3)
        m("head", "torus", (0.24, 0.27, 0.01), (0, 0.78, 0.002), mat=chalk)
        for (x, y, l, a) in ((-0.2, 0.2, 0.75, 0), (0.2, 0.2, 0.75, 0), (-0.12, -0.55, 0.85, 6), (0.12, -0.55, 0.85, -6),
                             (-0.45, 0.35, 0.65, 35), (0.45, 0.35, 0.65, -35)):
            m("line", "box", (0.025, l, 0.004), (x, y, 0.002), rot=(0, 0, math.radians(a)), mat=chalk)
    else:  # unknown type: an evidence box with a label
        m("evidence", "box", (0.25 * k, 0.18 * k, 0.14 * k), (0, 0, 0.07 * k), mat=material("cardboard", "#a07a4a", 0.8), bevel=0.005)
        m("tag", "box", (0.12 * k, 0.005, 0.06 * k), (0, -0.093 * k, 0.07 * k), mat=paper)
    return root


# ----------------------------------------------------------------- mannequin characters

class Rig:
    """A faceless clay mannequin built from simple shapes, with joints we can keyframe."""

    def __init__(self, name, spec):
        s = float(spec.get("height", 1.75)) / 1.75
        build = {"slim": 0.88, "broad": 1.18}.get(spec.get("build"), 1.0)
        shirt = material(f"shirt_{spec.get('color', 'grey')}", spec.get("color", "grey"), 0.75)
        pants = material(f"pants_{spec.get('pants', 'charcoal')}", spec.get("pants", "charcoal"), 0.8)
        skin = material(f"skin_{spec.get('skin', 'clay')}", SKIN.get(spec.get("skin"), SKIN["clay"]), 0.55)
        shoe = material("shoes", "#141416", 0.45)
        self.root = empty(name)
        self.root.scale = (s, s, s)
        R = self.root
        self.hips = empty("hips", (0, 0, 0.93), R)
        self.torso = mesh("torso", "sphere", (0.44 * build, 0.25 * build, 0.66), (0, 0, 0.32), mat=shirt, parent=self.hips)
        self.chest = empty("chest", (0, 0, 0.32), self.hips)
        self.neck = empty("neck", (0, 0, 0.3), self.chest)
        mesh("neck_m", "cyl", (0.09, 0.09, 0.1), (0, 0, 0.02), mat=skin, parent=self.neck)
        self.head = empty("head", (0, 0, 0.06), self.neck)
        self.head_mesh = mesh("head_m", "sphere", (0.21, 0.23, 0.26), (0, 0, 0.12), mat=skin, parent=self.head)
        self.limbs = {}
        for side, sx in (("L", 1), ("R", -1)):
            sh = empty(f"shoulder_{side}", (sx * 0.24 * build, 0, 0.23), self.chest)
            mesh("upper_arm", "cyl", (0.1, 0.1, 0.32), (0, 0, -0.16), mat=shirt, parent=sh)
            el = empty(f"elbow_{side}", (0, 0, -0.32), sh)
            mesh("forearm", "cyl", (0.085, 0.085, 0.29), (0, 0, -0.145), mat=shirt, parent=el)
            mesh("hand", "sphere", (0.08, 0.06, 0.11), (0, 0, -0.33), mat=skin, parent=el)
            hp = empty(f"hip_{side}", (sx * 0.1 * build, 0, -0.02), self.hips)
            mesh("thigh", "cyl", (0.14, 0.14, 0.45), (0, 0, -0.225), mat=pants, parent=hp)
            kn = empty(f"knee_{side}", (0, 0, -0.45), hp)
            mesh("shin", "cyl", (0.11, 0.11, 0.44), (0, 0, -0.22), mat=pants, parent=kn)
            mesh("foot", "box", (0.11, 0.24, 0.07), (0, -0.05, -0.45), mat=shoe, parent=kn, bevel=0.02)
            self.limbs[side] = dict(shoulder=sh, elbow=el, hip=hp, knee=kn)
        acc = (spec.get("accessory") or "").lower()
        hm = self.head
        if acc in ("hat", "fedora"):
            hat = material("hat", spec.get("hat_color", "charcoal"), 0.7)
            mesh("brim", "cyl", (0.36, 0.36, 0.02), (0, 0, 0.22), mat=hat, parent=hm)
            mesh("crown", "cyl", (0.22, 0.22, 0.13), (0, 0, 0.29), mat=hat, parent=hm)
        elif acc == "cap":
            hat = material("cap", spec.get("hat_color", "navy"), 0.7)
            mesh("cap", "sphere", (0.23, 0.25, 0.16), (0, 0, 0.2), mat=hat, parent=hm)
            mesh("peak", "box", (0.18, 0.14, 0.015), (0, -0.15, 0.17), mat=hat, parent=hm)
        elif acc == "glasses":
            g = material("frames", "#141416", 0.3)
            for sx in (-1, 1):
                mesh("lens", "torus", (0.06, 0.06, 0.05), (sx * 0.05, -0.115, 0.14), rot=(math.radians(90), 0, 0), mat=g, parent=hm)
        elif acc == "mask":
            mesh("mask", "box", (0.23, 0.05, 0.05), (0, -0.1, 0.15), mat=material("mask", "#101012", 0.6), parent=hm)
        elif acc in ("hair", "long_hair"):
            hair = material("hair", spec.get("hair_color", "#2a1d14"), 0.7)
            mesh("hair", "sphere", (0.23, 0.25, 0.2), (0, 0.02, 0.19), mat=hair, parent=hm)
            if acc == "long_hair":
                mesh("hair_back", "box", (0.22, 0.08, 0.26), (0, 0.1, 0.03), mat=hair, parent=hm, bevel=0.03)
        elif acc == "tie":
            mesh("tie", "box", (0.06, 0.02, 0.3), (0, -0.125 * build, 0.1), mat=material("tie", ACCENT, 0.6), parent=self.chest)
        elif acc == "apron":
            mesh("apron", "box", (0.32, 0.02, 0.5), (0, -0.13 * build, -0.1), mat=material("apron", "#e8e4dc", 0.8), parent=self.chest)

    # --- pose helpers (angles in degrees, X = swing forward(-)/back(+))
    def j(self, side, joint):
        return self.limbs[side][joint]

    def pose(self, frame, **angles):
        """angles like armL=-30, armR=20, elbowL=-20, legL=..., kneeL=..., head_z=..., chest_x=..."""
        mapping = {
            "armL": (self.j("L", "shoulder"), 0), "armR": (self.j("R", "shoulder"), 0),
            "armL_side": (self.j("L", "shoulder"), 1), "armR_side": (self.j("R", "shoulder"), 1),
            "elbowL": (self.j("L", "elbow"), 0), "elbowR": (self.j("R", "elbow"), 0),
            "legL": (self.j("L", "hip"), 0), "legR": (self.j("R", "hip"), 0),
            "kneeL": (self.j("L", "knee"), 0), "kneeR": (self.j("R", "knee"), 0),
            "head_z": (self.head, 2), "head_x": (self.head, 0), "chest_x": (self.chest, 0), "chest_z": (self.chest, 2),
        }
        for k, v in angles.items():
            obj, axis = mapping[k]
            e = list(obj.rotation_euler)
            e[axis] = math.radians(v)
            obj.rotation_euler = e
            obj.keyframe_insert("rotation_euler", index=axis, frame=frame)

    def neutral(self, frame):
        self.pose(frame, armL=0, armR=0, armL_side=4, armR_side=-4, elbowL=-8, elbowR=-8, legL=0, legR=0,
                  kneeL=0, kneeR=0, head_z=0, head_x=0, chest_x=0, chest_z=0)
        self.hips.location = (0, 0, 0.93)
        self.hips.keyframe_insert("location", frame=frame)


def face_angle(dx, dy):
    """Z rotation that makes a mannequin (built facing -Y) face direction (dx, dy)."""
    return math.atan2(dx, -dy)


# ----------------------------------------------------------------- animation of one appearance

def animate(rig, action, f0, f1, place, cam_pos, target_pos, chair, door):
    R = rig.root
    rng = random.Random(R.name)
    dur = max(1, f1 - f0)
    to_cam = face_angle(cam_pos.x - place.x, cam_pos.y - place.y)
    to_cam = to_cam * 0.55  # three-quarter turn toward the camera reads better than staring into it
    facing = to_cam
    if target_pos is not None and action in ("point", "look", "talk", "open_door", "lock_door", "knock"):
        facing = face_angle(target_pos.x - place.x, target_pos.y - place.y)

    last = {}

    def put(frame, loc, rz, rx=0.0):
        R.location = loc
        R.rotation_euler = (rx, 0, rz)
        R.keyframe_insert("location", frame=frame)
        R.keyframe_insert("rotation_euler", frame=frame)
        if frame >= last.get("frame", -1):
            last.update(frame=frame, loc=Vector(loc), rot=(rx, 0, rz))

    def hold_to_end():
        # Keep the last pose until the cut, then pop offscreen (a constant key stops the
        # in-between frames from sliding toward the offscreen position).
        if not last:
            return
        set_interp("CONSTANT")
        R.location = last["loc"]
        R.rotation_euler = last["rot"]
        R.keyframe_insert("location", frame=f1)
        R.keyframe_insert("rotation_euler", frame=f1)
        set_interp("BEZIER")

    # offscreen before and after this shot (constant keys so it pops in/out on the cut)
    set_interp("CONSTANT")
    R.location = OFFSCREEN
    R.keyframe_insert("location", frame=max(1, f0 - 1))
    R.location = OFFSCREEN
    R.keyframe_insert("location", frame=f1 + 1)
    set_interp("BEZIER")

    rig.neutral(f0)

    def walk_cycle(a, b, speed=1.0):
        step = max(4, int(FPS * 0.5 / speed))
        fr, n = a, 0
        while fr <= b:
            s = 1 if n % 2 == 0 else -1
            amp = 26 * speed ** 0.5
            rig.pose(fr, legL=s * amp, legR=-s * amp, kneeL=max(0, -s) * 35 + 5, kneeR=max(0, s) * 35 + 5,
                     armL=-s * 18, armR=s * 18, elbowL=-15, elbowR=-15)
            fr += step
            n += 1
        rig.neutral(b + 1)

    def idle(a, b, nervous=False):
        fr = a
        period = int(FPS * (0.7 if nervous else 1.8))
        while fr <= b:
            rig.pose(fr, chest_x=rng.uniform(-2, 2), head_z=rng.uniform(-25, 25) if nervous else rng.uniform(-8, 8),
                     head_x=rng.uniform(-4, 6))
            fr += period

    if action in ("walk", "enter"):
        start = door if door is not None else place + Vector((-3.0, 0.6, 0))
        mid = f0 + int(dur * 0.6)
        heading = face_angle(place.x - start.x, place.y - start.y)
        set_interp("LINEAR")
        put(f0, start, heading)
        put(mid, place, heading)
        set_interp("BEZIER")
        walk_cycle(f0, mid)
        put(min(f1, mid + 8), place, facing)
        idle(mid + 8, f1)
    elif action in ("run", "exit", "leave"):
        end = door if door is not None else place + Vector((-3.5, 0, 0))
        heading = face_angle(end.x - place.x, end.y - place.y)
        set_interp("LINEAR")
        put(f0, place, heading)
        put(f1 - 1, end, heading)
        set_interp("BEZIER")
        walk_cycle(f0, f1, speed=1.8)
    elif action == "sit" and chair is not None:
        cx, cy, ca = chair
        seat = Vector((cx, cy, 0)) + (place - place)  # chair position is absolute
        put(f0, seat, ca)
        rig.hips.location = (0, 0.12, 0.52)
        rig.hips.keyframe_insert("location", frame=f0)
        rig.pose(f0, legL=-88, legR=-88, kneeL=88, kneeR=88, armL=-35, armR=-35, elbowL=-30, elbowR=-30)
        idle(f0 + 4, f1)
    elif action == "fall":
        put(f0, place, facing)
        hit = f0 + max(6, int(dur * 0.35))
        put(hit, place, facing)
        put(hit + 14, place + Vector((0, 0.1, 0.12)), facing, math.radians(-88))
        rig.pose(hit, armL=-40, armR=-40)
        rig.pose(hit + 14, armL=-160, armR=-150, legL=10, legR=-6)
    elif action in ("lying", "body", "unconscious"):
        put(f0, place + Vector((0, 0, 0.12)), rng.uniform(-0.6, 0.6), math.radians(-88))
        rig.pose(f0, armL=-150, armR=-30, legL=12, legR=-8, kneeL=20)
    elif action == "turn":
        put(f0, place, facing + math.pi)
        t = f0 + int(dur * 0.4)
        put(t, place, facing + math.pi)
        put(t + 14, place, facing)
        idle(t + 14, f1)
    elif action in ("point", "open_door", "lock_door", "knock"):
        put(f0, place, facing)
        idle(f0, f1)
        up = f0 + min(12, dur // 3)
        rig.pose(up, armR=-84, elbowR=0, armR_side=-6)
    elif action == "look":
        put(f0, place, to_cam)
        idle(f0, f0 + dur // 3)
        tw = math.degrees(facing - to_cam)
        rig.pose(f0 + dur // 3 + 6, head_z=max(-70, min(70, tw)))
    elif action == "talk":
        put(f0, place, facing)
        fr = f0
        while fr < f1:
            rig.pose(fr, armR=rng.uniform(-45, -15), elbowR=rng.uniform(-60, -30), head_x=rng.uniform(-6, 6))
            fr += int(FPS * 0.6)
    elif action == "crouch":
        put(f0, place, facing)
        rig.hips.location = (0, 0.05, 0.55)
        rig.hips.keyframe_insert("location", frame=f0 + 6)
        rig.pose(f0 + 6, legL=-70, legR=-60, kneeL=120, kneeR=110, chest_x=-25, armL=-50, armR=-60)
    elif action == "hands_up":
        put(f0, place, to_cam)
        rig.pose(f0 + 8, armL=-170, armR=-170, elbowL=-10, elbowR=-10)
        idle(f0 + 8, f1, nervous=True)
    else:  # idle / nervous / stand
        put(f0, place, facing)
        idle(f0, f1, nervous=(action == "nervous"))
    hold_to_end()


# ----------------------------------------------------------------- Mixamo actors (rigged characters + animations)

ANIM_CACHE = {}
LOOPING = {"idle", "walk", "run", "talk", "nervous", "look", "sit", "sneak", "phone", "type", "cry", "angry",
           "think"}
# action -> animations, best first (story.py sends the same table in the plan)
ACTION_ANIMS = {
    "idle": ["idle"], "nervous": ["nervous", "look", "idle"], "walk": ["walk"], "run": ["run", "walk"],
    "point": ["point", "talk", "idle"], "look": ["look", "idle"], "talk": ["talk", "point", "idle"],
    "sit": ["sit"], "turn": ["turn", "idle"], "fall": ["collapse"], "lying": ["collapse"],
    "crouch": ["sneak", "nervous", "idle"], "hands_up": ["hands_up", "nervous", "idle"],
    "drink": ["drink", "idle"], "open_door": ["open_door", "pickup", "point", "idle"],
    "lock_door": ["open_door", "pickup", "point", "idle"], "knock": ["knock", "point", "idle"],
    "pickup": ["pickup", "point", "idle"], "phone": ["phone", "talk", "idle"], "type": ["type", "sit", "idle"],
    "sneak": ["sneak", "walk"], "cry": ["cry", "nervous", "idle"], "angry": ["angry", "talk", "point", "idle"],
    "think": ["think", "look", "idle"],
}


def anim_for(action):
    """The first animation of this action's list that was loaded; idle when none."""
    for k in ACTION_ANIMS.get(action, ["idle"]):
        if ANIM_CACHE.get(k):
            return k
    return "idle"


def action_fcurves(action):
    try:
        fc = action.fcurves   # Blender 4.x and older
        if len(fc):
            return list(fc)
    except Exception:
        pass
    out = []
    for layer in getattr(action, "layers", []):   # Blender 4.4+ / 5.x slotted actions
        for strip in layer.strips:
            for cb in getattr(strip, "channelbags", []):
                out.extend(cb.fcurves)
    return out


def _bone_prefix(names):
    for n in names:
        if n.endswith("Hips"):
            return n[:-4]
    return None


def load_animation(name, path):
    """Import a Mixamo 'without skin' FBX once and keep only its action."""
    if name in ANIM_CACHE:
        return ANIM_CACHE[name]
    before_o, before_a = set(bpy.data.objects), set(bpy.data.actions)
    try:
        bpy.ops.import_scene.fbx(filepath=path)
    except Exception as e:
        warn(f"Animation {path} couldn't be imported: {e}")
        ANIM_CACHE[name] = None
        return None
    new_objs = [o for o in bpy.data.objects if o not in before_o]
    act = None
    for o in new_objs:
        if o.type == "ARMATURE" and o.animation_data and o.animation_data.action:
            act = o.animation_data.action
    if act is None:
        new_a = [a for a in bpy.data.actions if a not in before_a]
        act = new_a[0] if new_a else None
    for o in new_objs:
        bpy.data.objects.remove(o, do_unlink=True)
    if act is None:
        ANIM_CACHE[name] = None
        return None
    act.name = f"RS_{name}"
    act.use_fake_user = True
    bones = []
    for fc in action_fcurves(act):
        m = re.match(r'pose\.bones\["([^"]+)"\]', fc.data_path)
        if m:
            bones.append(m.group(1))
    ANIM_CACHE[name] = (act, _bone_prefix(bones))
    return ANIM_CACHE[name]


class Actor:
    """One rigged character for the whole video; each shot adds its animation on its own NLA track."""

    def __init__(self, cid, path, height):
        self.cid = cid
        self.root = import_asset(path, f"ACTOR_{cid}", height, axis="height")
        self.arm = None
        if self.root:
            stack = list(self.root.children)
            while stack:
                o = stack.pop()
                if o.type == "ARMATURE":
                    self.arm = o
                    break
                stack.extend(o.children)
        self.ok = self.root is not None and self.arm is not None
        self.last_end = -10
        self.highlights = []
        if self.ok:
            ad = self.arm.animation_data or self.arm.animation_data_create()
            ad.action = None
            prefix = None
            for v in ANIM_CACHE.values():
                if v and v[1]:
                    prefix = v[1]
                    break
            mine = _bone_prefix([b.name for b in self.arm.data.bones])
            if prefix and mine is not None and mine != prefix:
                # e.g. "mixamorig1:" vs "mixamorig:": rename bones (vertex groups follow)
                for b in self.arm.data.bones:
                    if b.name.startswith(mine):
                        b.name = prefix + b.name[len(mine):]
            self.root.location = OFFSCREEN
            set_interp("CONSTANT")
            self.root.keyframe_insert("location", frame=0)
            set_interp("BEZIER")

    def strip(self, _track, anim, a, b, hold=False, last_frame=False):
        """Each piece of animation goes on its own NLA track (newer tracks win where they overlap)."""
        if not ANIM_CACHE.get(anim):
            anim = anim_for(anim) if anim in ACTION_ANIMS else "idle"
        entry = ANIM_CACHE.get(anim) or ANIM_CACHE.get("idle")
        if not entry or b < a:
            return None
        act = entry[0]
        track = self.arm.animation_data.nla_tracks.new()
        track.name = f"{anim}_{a}"
        st = track.strips.new(f"{anim}_{a}", int(a), act)
        try:
            if getattr(act, "slots", None) and len(act.slots) and hasattr(st, "action_slot"):
                st.action_slot = act.slots[0]
        except Exception:
            pass
        s0, s1 = act.frame_range
        if last_frame:
            st.action_frame_start = max(s0, s1 - 1)
            st.action_frame_end = s1
            st.repeat = max(1.0, float(b - a))
        elif anim in LOOPING:
            st.repeat = max(0.1, (b - a + 1) / max(1.0, s1 - s0))
        st.extrapolation = "HOLD_FORWARD" if (hold or last_frame) else "NOTHING"
        st.blend_in = st.blend_out = 0
        return st

    def animate(self, action, f0, f1, place, cam_pos, target_pos, chair, door):
        R = self.root
        dur = max(1, f1 - f0)
        to_cam = face_angle(cam_pos.x - place.x, cam_pos.y - place.y) * 0.55
        facing = to_cam
        if target_pos is not None and action in ("point", "look", "talk", "open_door", "lock_door", "knock"):
            facing = face_angle(target_pos.x - place.x, target_pos.y - place.y)
        set_interp("CONSTANT")
        if self.last_end < f0 - 1:
            R.location = OFFSCREEN
            R.keyframe_insert("location", frame=max(1, f0 - 1))
        R.location = OFFSCREEN
        R.keyframe_insert("location", frame=f1 + 1)
        set_interp("BEZIER")
        track = None

        def put(frame, loc, rz, interp="CONSTANT"):
            set_interp(interp)
            R.location = loc
            R.rotation_euler = (0, 0, rz)
            R.keyframe_insert("location", frame=frame)
            R.keyframe_insert("rotation_euler", frame=frame)
            set_interp("BEZIER")

        anim = anim_for(action)
        if action == "sit" and chair is None:
            anim = "idle"   # nothing to sit on here: stand, never sit in mid-air
        if action in ("walk", "enter", "sneak"):
            start = door if door is not None else place + Vector((-3.0, 0.6, 0))
            mid = f0 + int(dur * 0.6)
            walk_len = 1.35 * (mid - f0) / FPS             # walking speed ~1.35 m/s
            d = place - start
            d.z = 0
            if d.length > walk_len:
                start = place - d.normalized() * walk_len
            heading = face_angle(place.x - start.x, place.y - start.y)
            put(f0, start, heading, "LINEAR")
            put(mid, place, heading, "LINEAR")
            put(min(f1, mid + 8), place, facing)
            self.strip(track, anim_for("sneak") if action == "sneak" else "walk", f0, mid)
            self.strip(track, "idle", mid + 1, f1)
        elif action in ("run", "exit", "leave"):
            end = door if door is not None else place + Vector((-3.5, 0, 0))
            heading = face_angle(end.x - place.x, end.y - place.y)
            put(f0, place, heading, "LINEAR")
            put(f1 - 1, end, heading, "LINEAR")
            self.strip(track, anim_for("run"), f0, f1)
        elif action == "sit" and chair is not None:
            put(f0, Vector((chair[0], chair[1], 0)), chair[2])
            self.strip(track, "sit", f0, f1)
        elif action == "turn":
            t = f0 + int(dur * 0.35)
            put(f0, place, facing + math.pi)
            put(t, place, facing + math.pi, "BEZIER")
            put(t + 16, place, facing, "BEZIER")
            self.strip(track, "idle", f0, t - 1)
            self.strip(track, "walk", t, t + 16)
            self.strip(track, "idle", t + 17, f1)
        elif action == "fall":
            hit = f0 + max(6, int(dur * 0.3))
            put(f0, place, facing)
            self.strip(track, anim_for("nervous"), f0, hit - 1)
            self.strip(track, "collapse", hit, f1, hold=True)
        elif action in ("lying", "body", "unconscious"):
            put(f0, place, facing)
            self.strip(track, "collapse", f0, f1, last_frame=True)
        else:
            put(f0, place, facing)
            self.strip(track, anim, f0, f1, hold=anim not in LOOPING)
        # hold the final position until the cut
        set_interp("CONSTANT")
        R.keyframe_insert("location", frame=f1)
        R.keyframe_insert("rotation_euler", frame=f1)
        set_interp("BEZIER")
        self.last_end = f1


# ----------------------------------------------------------------- cameras

def make_camera(name, lens):
    cd = bpy.data.cameras.new(name)
    cd.lens = lens
    cd.clip_start = 0.02
    cd.clip_end = 200
    o = bpy.data.objects.new(name, cd)
    collection().objects.link(o)
    target = empty(name + "_target")
    c = o.constraints.new("TRACK_TO")
    c.target = target
    c.track_axis = "TRACK_NEGATIVE_Z"
    c.up_axis = "UP_Y"
    return o, target


def camera_moves(shot_type, focus, set_origin, size=0.3, ceiling=False, variant=0, normal=None):
    """Returns (lens, start_pos, end_pos, start_target, end_target, dof) in world space.
    `variant` changes side, angle and height, so the same subject is never filmed the same way twice."""
    res = _camera_moves(shot_type, focus, set_origin, size, ceiling, variant)
    if shot_type in ("closeup", "closeup_prop", "clue", "insert", "character", "medium", "portrait",
                     "reveal", "face", "low", "low_angle"):
        lens, p0, p1, t0, t1, dof = res
        az = (0, 28, -28, 45, -12)[variant % 5]
        if normal is not None and normal.y > -0.5:
            # e.g. a door on the side wall: film it from inside the room
            az += math.degrees(math.atan2(normal.x, -normal.y))
        dz = (0, 0.12, -0.08, 0.2, 0.05)[variant % 5] * (2 if shot_type in ("closeup", "clue", "insert") else 1)
        p0 = _orbit(p0, focus, az) + Vector((0, 0, dz))
        p1 = _orbit(p1, focus, az) + Vector((0, 0, dz))
        lens = lens * (1.0, 0.85, 1.15, 0.9, 1.05)[variant % 5]
        res = (lens, p0, p1, t0, t1, dof)
    return res


def _orbit(p, centre, degrees):
    a = math.radians(degrees)
    d = p - centre
    return centre + Vector((d.x * math.cos(a) - d.y * math.sin(a), d.x * math.sin(a) + d.y * math.cos(a), d.z))


def _camera_moves(shot_type, focus, set_origin, size=0.3, ceiling=False, variant=0):
    O = set_origin
    f = focus
    side = (1, -1)[variant % 2]
    if ceiling and shot_type == "establishing":
        return 16, O + Vector((side * 3.1, -0.6, 2.85)), O + Vector((side * 2.3, 0.3, 2.55)), \
            O + Vector((0, 4.6, 0.7)), O + Vector((0, 4.4, 0.9)), None
    if ceiling and shot_type == "wide":
        return 20, O + Vector((side * 1.2, -1.2, 1.75)), O + Vector((side * 0.8, -0.4, 1.65)), \
            O + Vector((0, 4.2, 1.05)), O + Vector((0, 4.3, 1.05)), None
    if ceiling and shot_type in ("overhead", "top"):
        return 16, f + Vector((0.01, -0.35, 2.95 - f.z)), f + Vector((0.01, -0.25, 2.6 - f.z)), f, f, None
    if shot_type in ("establishing",):
        return 18, O + Vector((side * 1.0, -4.2, 5.2)), O + Vector((side * 0.4, -3.0, 3.4)), \
            O + Vector((0, 4.5, 0.4)), O + Vector((0, 4.2, 0.9)), None
    if shot_type in ("wide",):
        return 18, O + Vector((side * 1.4, -3.4, 2.5)), O + Vector((side * 0.9, -2.5, 2.2)), \
            O + Vector((0, 4.0, 1.0)), O + Vector((0, 4.2, 1.0)), None
    if shot_type in ("closeup", "closeup_prop", "clue", "insert"):
        d = max(0.45, size * 3.2)
        return 50, f + Vector((side * d * 0.45, -d, d * 0.55)), f + Vector((side * d * 0.15, -d * 0.75, d * 0.42)), \
            f, f, (f, 2.2)
    if shot_type in ("character", "medium", "portrait"):
        head = f + Vector((0, 0, 1.45))
        return 35, head + Vector((side * 0.5, -2.7, 0.05)), head + Vector((side * 0.3, -2.1, 0.0)), \
            head + Vector((0, 0, -0.15)), head + Vector((0, 0, -0.1)), (head, 2.8)
    if shot_type in ("reveal", "face"):
        head = f + Vector((0, 0, 1.6))
        return 50, head + Vector((side * 0.3, -2.6, -0.1)), head + Vector((side * 0.1, -1.6, -0.05)), \
            head + Vector((0, 0, -0.1)), head + Vector((0, 0, -0.08)), (head, 2.0)
    if shot_type in ("overhead", "top"):
        return 24, f + Vector((0.01, -0.3, 6.0)), f + Vector((0.01, -0.2, 4.6)), f, f, None
    if shot_type in ("dolly", "track", "pan"):
        y = f.y - 3.0
        return 28, Vector((f.x - 2.2, y, 1.6)), Vector((f.x + 2.2, y, 1.5)), f + Vector((0, 0, 0.8)), \
            f + Vector((0, 0, 0.8)), None
    if shot_type in ("lineup",):
        return 26, O + Vector((0, 1.6, 1.45)), O + Vector((0, 2.3, 1.42)), O + Vector((0, 6.5, 1.3)), \
            O + Vector((0, 6.5, 1.32)), None
    if shot_type in ("low", "low_angle"):
        return 24, f + Vector((side * 0.8, -2.2, 0.3)), f + Vector((side * 0.5, -1.8, 0.35)), \
            f + Vector((0, 0, 1.3)), f + Vector((0, 0, 1.4)), None
    # default: medium wide
    return 24, f + Vector((side * 1.0, -4.0, 1.9)), f + Vector((side * 0.6, -3.3, 1.8)), \
        f + Vector((0, 0, 0.9)), f + Vector((0, 0, 0.9)), None


# ----------------------------------------------------------------- camera moves

MOVES = {   # moves that suit each shot type, in order of preference
    "closeup": ["push_in", "orbit", "pull_out", "truck"],
    "overhead": ["spin", "push_in"],
    "character": ["orbit", "push_in", "crane_down", "truck", "tilt"],
    "low": ["crane_up", "push_in", "orbit"],
    "reveal": ["push_in"],
    "wide": ["truck", "crane_down", "pan", "pull_out"],
    "establishing": ["crane_down", "pan"],
    "dolly": ["truck"],
    "lineup": ["truck"],
}
ALL_MOVES = {"push_in", "pull_out", "orbit", "pan", "tilt", "crane_down", "crane_up", "truck", "spin", "follow",
             "static"}


def smooth(u):
    """Ease in and out (smootherstep): moves start and land gently."""
    return u * u * u * (u * (6 * u - 15) + 10)


def pick_move(stype, wanted, si, last, walking):
    if wanted in ALL_MOVES:
        return wanted
    if walking:
        return "follow"
    group = {"closeup_prop": "closeup", "clue": "closeup", "insert": "closeup", "top": "overhead",
             "medium": "character", "portrait": "character", "face": "reveal", "low_angle": "low"}.get(stype, stype)
    options = MOVES.get(group, ["push_in", "orbit", "truck"])
    pick = options[si % len(options)]
    if pick == last and len(options) > 1:
        pick = options[(si + 1) % len(options)]
    return pick


def camera_path(move, p1, t1, strength, side):
    """Returns f(u) -> (camera, target) for u in 0..1, ending on the framing (p1, t1)."""
    r = p1 - t1
    flat = Vector((r.x, r.y, 0))
    tangent = Vector((-flat.y, flat.x, 0)).normalized() if flat.length > 1e-4 else Vector((1, 0, 0))
    s = strength
    k = min(1.0, r.length / 2.5)   # slides, cranes and tilts shrink for close subjects (keeps them in frame)

    def path(u):
        e = smooth(u)
        if move == "push_in":
            return t1 + r * (1 + 0.6 * s * (1 - e)), t1
        if move == "pull_out":
            return t1 + r * (0.75 + 0.5 * s * e), t1
        if move == "orbit":
            return _orbit(p1, t1, side * (-38 * s * (1 - e) + 8 * s * e)), t1
        if move == "pan":
            return p1 + (t1 - p1) * 0.08 * e, t1 + tangent * (side * 1.6 * s * k * (1 - e))
        if move == "tilt":
            return t1 + r * (1 + 0.15 * (1 - e)), t1 + Vector((0, 0, -0.85 * s * k * (1 - e)))
        if move == "crane_down":
            return p1 + Vector((0, 0, 1.0 * s * k * (1 - e))), t1 + Vector((0, 0, -0.2 * s * k * (1 - e)))
        if move == "crane_up":
            return p1 + Vector((0, 0, -0.6 * s * k * (1 - e))), t1
        if move == "truck":
            return p1 + tangent * (side * 1.3 * s * k * (1 - e)), t1 + tangent * (side * 0.35 * s * k * (1 - e))
        if move == "spin":
            return _orbit(p1, t1, side * 55 * s * (1 - e)) + Vector((0, 0, 0.5 * s * k * (1 - e))), t1
        if move == "follow":
            return p1 + tangent * (side * 0.5 * s * k * (1 - e)), t1
        return p1, t1   # static
    return path


def clamp_inside(c, L):
    """Keep cameras inside an interior set (no shooting through walls or the ceiling)."""
    if not L.ceiling:
        return c
    o = L.origin
    x = min(max(c.x, o.x - W / 2 + 0.3), o.x + W / 2 - 0.3)
    y = min(max(c.y, o.y - 4.0), o.y + D - 0.35)
    z = min(max(c.z, 0.2), H - 0.18)
    return Vector((x, y, z))


# ----------------------------------------------------------------- render settings

def configure_render(scene, plan, mode, engine_override):
    engine_set = None
    wanted = [engine_override] if engine_override else ["BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"]
    for eng in wanted:
        try:
            scene.render.engine = eng
            engine_set = eng
            break
        except TypeError:
            pass
    if engine_set is None:
        raise RuntimeError("Blender's EEVEE render engine was not found.")
    r = scene.render
    r.resolution_x, r.resolution_y = 1080, 1920
    r.resolution_percentage = {"preview": 40, "draft": 50}.get(mode, 100)
    if plan.get("resolution_percent"):  # developer/testing override
        r.resolution_percentage = int(plan["resolution_percent"])
    r.fps = FPS
    samples = {"preview": 12, "draft": 24}.get(mode, int(plan.get("samples", 48)))
    if plan.get("samples_override"):
        samples = int(plan["samples_override"])
    try:
        scene.eevee.taa_render_samples = samples
    except Exception:
        pass
    if engine_set == "CYCLES":
        scene.cycles.samples = 8
        scene.cycles.device = "CPU"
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
    fx = plan.get("fx", {})
    if mode != "preview" and fx.get("motion_blur", True):
        try:
            r.use_motion_blur = True
            r.motion_blur_shutter = 0.35
            r.motion_blur_position = "START"   # blur toward the next frame: no smear when a shot cuts in
        except Exception:
            pass
    for attr, val in (("volumetric_end", 30.0), ("volumetric_samples", 48 if mode != "preview" else 24),
                      ("use_volumetric_shadows", True)):
        try:
            setattr(scene.eevee, attr, val)
        except Exception:
            pass
    if fx.get("glow", True):
        setup_glow(scene, float(fx.get("glow_strength", 0.45)))
    set_frame_format(scene, mode)
    return engine_set


def set_frame_format(scene, mode="final"):
    """Video frames as high-quality JPEG (about 8x smaller than PNG, same look after H.264);
    preview stills as PNG."""
    s = scene.render.image_settings
    if mode == "preview":
        s.file_format = "PNG"
    else:
        s.file_format = "JPEG"
        try:
            s.quality = 95
        except Exception:
            pass
    try:
        s.color_mode = "RGB"
    except Exception:
        pass


# ----------------------------------------------------------------- main build

def build(plan, assets_dir):
    scene = bpy.context.scene
    first_mood = (plan.get("locations") or [{}])[0].get("mood", "night")
    setup_world(scene, plan, first_mood)
    load_user_materials(assets_dir)
    fx = plan.get("fx", {})

    random.seed(plan.get("title", "story"))
    shots = plan["shots"]
    total = plan["total_frames"]
    scene.frame_start, scene.frame_end = 1, total

    # -- locations (plus the line-up room if a shot needs it)
    loc_specs = {l["id"]: l for l in plan.get("locations", [])}
    if any(s.get("shot") == "lineup" for s in shots):
        loc_specs.setdefault("__lineup", {"id": "__lineup", "type": "lineup", "mood": "day"})
    locs = {}
    alarm_lights = []
    for i, (lid, spec) in enumerate(loc_specs.items()):
        L = Location(lid, spec.get("type", "apartment"), spec.get("mood", "night"), (i * SPACING, 0, 0))
        L.weather = spec.get("weather", "clear")
        L.textures = (plan.get("surfaces") or {}).get(lid, {})
        set_file = find_asset(assets_dir, "sets", lid, spec.get("type")) if spec.get("type") != "lineup" else None
        own_lights = load_user_set(L, set_file) if set_file else None
        if own_lights is None:
            build_set(L)
        if own_lights:
            al = None
            if L.mood == "alarm":
                al = light("alarm", "POINT", (0, 5.5, 2.9), 0, (1, 0.1, 0.08), 0.3, parent=L.root)
        else:
            al = light_set(L)
        if al:
            alarm_lights.append(al)
        if fx.get("fog", True):
            add_fog(L, float(fx.get("fog_strength", 1.0)) * (1.6 if L.weather != "clear" else 1.0))
        add_weather(L, plan["total_frames"])
        locs[lid] = L
    progress("blender", 15, "Sets built")

    # -- props (static per location, so a clue seen early is in the same spot later)
    props = {}
    for p in plan.get("props", []):
        L = locs.get(p.get("location")) or next(iter(locs.values()))
        pos, slot = L.slot(p.get("place", "table"))
        size = PROP_SIZES.get(p.get("type"), 0.3) * SCALE_UP
        asset = find_asset(assets_dir, "props", p.get("id"), p.get("asset"), p.get("type"))
        holder = empty(f"PROP_{p['id']}", L.p(*pos), L.root)
        holder.location = Vector(pos)
        if slot == "wall":
            holder.rotation_euler = (0, 0, 0) if pos.y > D - 0.5 else (0, 0, math.radians(90) * (1 if pos.x < 0 else -1))
            if p.get("type") not in ("painting", "clock"):
                holder.location.z = 1.2
        elif p.get("type") not in ("footprints", "chalk_outline"):
            holder.rotation_euler = (0, 0, random.uniform(-0.4, 0.4))
        root = None
        if asset:
            root = import_asset(asset, f"asset_{p['id']}", size)
            if root:
                root.parent = holder
        if root is None:
            root = build_prop(p.get("type", "evidence"), f"prop_{p['id']}", holder)
        if p.get("type") in ("painting", "clock") and slot == "wall":
            root.rotation_euler = (math.radians(0), 0, 0)
            root.location = (0, 0.02, -0.25 * SCALE_UP)
        props[p["id"]] = dict(holder=holder, root=root, size=size, location=L.id, on=[], label=p.get("label"))
    progress("blender", 25, "Props placed")

    used_angles = {}
    labels = []
    labelled = set()
    last_move = None
    follow_targets = []
    shot_focus = []
    # -- rigged characters (Mixamo) when the user supplied characters + animations
    char_specs = {c["id"]: c for c in plan.get("characters", [])}
    actors = {}
    anims = plan.get("animations") or {}
    if plan.get("action_anims"):
        ACTION_ANIMS.update(plan["action_anims"])
    if plan.get("cast") and "idle" in anims:
        for name, path in anims.items():
            if os.path.exists(path):
                load_animation(name, path)
        if ANIM_CACHE.get("idle"):
            for cid, path in plan["cast"].items():
                if not os.path.exists(path):
                    continue
                spec = char_specs.get(cid, {})
                act = Actor(cid, path, float(spec.get("height", 1.75)))
                if act.ok:
                    actors[cid] = act
                else:
                    warn(f"{path}: no rig found, using a mannequin for {cid}")
        progress("blender", 28, f"{len(actors)} characters cast, {sum(1 for v in ANIM_CACHE.values() if v)} animations")

    # -- shots
    alarm_on = []
    lineup_order = [c["id"] for c in plan.get("characters", [])]
    for si, shot in enumerate(shots):
        f0, f1 = shot["start_frame"], shot["end_frame"]
        lid = "__lineup" if shot.get("shot") == "lineup" else shot.get("location")
        L = locs.get(lid) or next(iter(locs.values()))
        if L.mood == "alarm":
            alarm_on.append((f0, f1))
        door = L.p(*L.places["door"]) if (L.custom or L.type not in ("alley", "lineup")) else L.p(-3.6, 1.0)

        # characters in this shot
        appearances = shot.get("characters", [])
        if shot.get("shot") == "lineup" and not appearances:
            appearances = [{"id": cid, "action": "idle"} for cid in lineup_order]
        positions = {}
        for ai, a in enumerate(appearances):
            if shot.get("shot") == "lineup":
                n = len(appearances)
                x = (ai - (n - 1) / 2) * (1.0 if n > 3 else 1.15)
                positions[a["id"]] = L.p(x, 6.3, 0)
            else:
                pl = a.get("place", "center")
                if pl in props and props[pl]["location"] == L.id:
                    pp = world_pos(props[pl]["holder"])
                    positions[a["id"]] = Vector((pp.x, pp.y - 0.75, 0))
                else:
                    positions[a["id"]] = L.p(*L.places.get(pl, L.places.get("center", PLACES["center"])))

        # focus point for the camera
        focus_id = shot.get("focus")
        normal = None
        if focus_id in L.features and focus_id not in props and focus_id not in positions:
            fpos, fsize, normal = L.features[focus_id]
            focus = L.p(*fpos)
            size = fsize
        elif focus_id in props:
            focus = world_pos(props[focus_id]["holder"]) + Vector((0, 0, props[focus_id]["size"] * 0.35))
            size = props[focus_id]["size"]
        elif focus_id in positions:
            focus = positions[focus_id]
            size = 1.8
        elif positions:
            focus = list(positions.values())[0]
            size = 1.8
        else:
            focus = L.p(0, 4.0, 0.8)
            size = 2.0
        stype = shot.get("shot", "wide")
        if stype in ("character", "medium", "portrait", "reveal", "face") and (focus_id in props or normal is not None):
            stype = "closeup"
        if stype in ("closeup", "closeup_prop", "clue", "insert") and focus_id not in props and focus_id in positions:
            stype = "character"

        vkey = (stype, focus_id or "", L.id)
        variant = used_angles.get(vkey, 0) + si
        used_angles[vkey] = used_angles.get(vkey, 0) + 1
        lens, p0, p1, t0, t1, dof = camera_moves(stype, focus, L.origin, size, ceiling=L.ceiling,
                                                 variant=variant, normal=normal)
        door_people = [a for a in appearances if (a.get("action") or "") in ("open_door", "lock_door", "knock")]
        if normal is not None and door_people and "door" in L.features:
            # someone at the door: film from the side so we see both the person and the door
            dpos = L.p(*L.features["door"][0])
            stand = Vector((dpos.x + 0.6 * normal.x, dpos.y + 0.6 * normal.y - 0.15, 0))
            mid = (dpos + stand) / 2
            tangent = Vector((-normal.y, normal.x, 0))
            if tangent.y > 0:
                tangent = -tangent
            lens = 28
            p0 = mid + normal * 2.3 + tangent * 1.5 + Vector((0, 0, 1.55 - mid.z))
            p1 = mid + normal * 1.8 + tangent * 1.2 + Vector((0, 0, 1.5 - mid.z))
            t0 = t1 = Vector((mid.x, mid.y, 1.15))
            dof = (t1, 2.8)
        if stype in ("wide", "establishing") and positions:
            # aim the wide at the people in it, not the middle of the room
            cx = sum(v.x for v in positions.values()) / len(positions) - L.origin.x
            shift = Vector((cx * 0.8, 0, 0))
            p0, p1, t0, t1 = p0 + shift, p1 + shift, t0 + shift, t1 + shift
        cam, target = make_camera(f"CAM_{si + 1:02d}", lens)
        # Camera move for this shot (push in, orbit, pan, tilt, crane, slide, follow...), eased in and out.
        walking = [a["id"] for a in appearances
                   if (a.get("action") or "") in ("walk", "enter", "run", "exit", "leave")
                   and (a["id"] == focus_id or stype in ("wide", "establishing"))]
        move = pick_move(stype, shot.get("move"), si + variant, last_move, bool(walking) and not door_people)
        if normal is not None and door_people:
            move = "truck"
        last_move = move
        strength = float(fx.get("camera_motion", 1.0))
        side = (1, -1)[(si + variant) % 2]
        path = camera_path(move, p1, t1, strength, side)
        shake = float(fx.get("handheld", 0.0)) * {"overhead": 0.3, "establishing": 0.5, "lineup": 0.5}.get(stype, 1.0)
        dist = max(0.3, (p1 - t1).length)
        amp = 0.0 if stype in ("closeup", "closeup_prop", "clue", "insert", "overhead", "top") else dist * 0.0015 * shake
        rng = random.Random(f"{plan.get('title')}-{si}")
        n = max(3, (f1 - f0) // 6)
        fe = empty(f"CAM_{si + 1:02d}_focus") if dof else None
        first_c, first_t = path(0.0)
        for k in range(n + 1):
            u = k / n
            fr = f0 + round(u * (f1 - f0))
            c, t = path(u)
            if amp and 0 < k < n:
                c = c + Vector((rng.uniform(-amp, amp), rng.uniform(-amp, amp), rng.uniform(-amp, amp))) * 0.35
            cam.location = clamp_inside(c, L)
            cam.keyframe_insert("location", frame=fr)
            target.location = t
            target.keyframe_insert("location", frame=fr)
            if fe is not None:   # rack focus: start a little in front of the subject, pull onto it
                near = first_t + (first_c - first_t) * 0.4
                w = min(1.0, (fr - f0) / 14.0)
                fe.location = near.lerp(t, smooth(w))
                fe.keyframe_insert("location", frame=fr)
        # whip-pan out of the shot just before the reveal
        if si + 1 < len(shots) and shots[si + 1].get("shot") == "reveal" and f1 - f0 > 20:
            c, t = path(1.0)
            tangent = Vector((-(c - t).y, (c - t).x, 0)).normalized()
            target.location = t + tangent * 3.5 * side
            target.keyframe_insert("location", frame=f1)
            target.location = t
            target.keyframe_insert("location", frame=f1 - 6)
        if walking:
            follow_targets.append((target, walking[0], si))
        if dof:
            cam.data.dof.use_dof = True
            cam.data.dof.focus_object = fe
            cam.data.dof.aperture_fstop = dof[1] * 0.85
        if stype in ("reveal", "face", "character", "medium", "portrait"):
            head = focus + Vector((0, 0, 1.5))
            lights = [light(f"face_key_{si}", "AREA", head + Vector((0.8, -1.6, 0.5)), 0, (1, 0.9, 0.8), 1.2),
                      light(f"face_rim_{si}", "AREA", head + Vector((-0.6, 1.2, 0.4)), 0,
                            (1, 0.15, 0.12) if stype in ("reveal", "face") else (0.7, 0.8, 1.0), 1.0)]
            for lo, energy in zip(lights, (60 if stype in ("reveal", "face") else 35, 90)):
                c = lo.constraints.new("TRACK_TO")
                c.target = target
                c.track_axis = "TRACK_NEGATIVE_Z"
                c.up_axis = "UP_Y"
                lo.data.energy = 0
                key(lo.data, "energy", max(1, f0 - 1), constant=True)
                lo.data.energy = energy
                key(lo.data, "energy", f0, constant=True)
                lo.data.energy = 0
                key(lo.data, "energy", f1 + 1, constant=True)
        m = scene.timeline_markers.new(f"shot{si + 1}", frame=f0)
        m.camera = cam
        if si == 0:
            scene.camera = cam

        # characters
        for a in appearances:
            cid = a["id"]
            spec = char_specs.get(cid, {"id": cid})
            place = positions[cid]
            asset = find_asset(assets_dir, "characters", cid, spec.get("asset"))
            target_pos = None
            tgt = a.get("target") or (focus_id if focus_id != cid else None)
            if tgt in props:
                target_pos = world_pos(props[tgt]["holder"])
            elif tgt in positions and tgt != cid:
                target_pos = positions[tgt]
            act_name = (a.get("action") or "idle").lower()
            if act_name in ("open_door", "lock_door", "knock") and "door" in L.features:
                dpos = L.p(*L.features["door"][0])
                place = Vector((dpos.x + 0.6 * L.features["door"][2].x, dpos.y + 0.6 * L.features["door"][2].y - 0.15, 0))
                target_pos = dpos
                positions[cid] = place
            if cid in actors:
                ch = (L.p(L.chair[0], L.chair[1]).x, L.p(L.chair[0], L.chair[1]).y, L.chair[2]) if L.chair else None
                actors[cid].animate((a.get("action") or "idle").lower(), f0, f1, place, p1, target_pos, ch, door)
                if cid in _as_list(shot.get("highlight")):
                    actors[cid].highlights.append((f0, f1))
                if shot.get("shot") == "lineup":
                    white = material("lineup_label", "#e8e4dc", 0.6, emission="#e8e4dc", strength=0.6)
                    text(f"label_{cid}_{si}", lineup_label(spec.get("name", cid)), place + Vector((0, 0.65, 2.3)),
                         size=0.16, mat=white)
                continue
            if asset:
                root = import_asset(asset, f"CHR_{cid}_{si}", float(spec.get("height", 1.75)), axis="height")
                if root:
                    rig_root = root
                    set_interp("CONSTANT")
                    rig_root.location = OFFSCREEN
                    rig_root.keyframe_insert("location", frame=max(1, f0 - 1))
                    rig_root.location = place
                    rig_root.rotation_euler = (0, 0, face_angle(p1.x - place.x, p1.y - place.y) * 0.55)
                    rig_root.keyframe_insert("location", frame=f0)
                    rig_root.keyframe_insert("rotation_euler", frame=f0)
                    rig_root.location = OFFSCREEN
                    rig_root.keyframe_insert("location", frame=f1 + 1)
                    set_interp("BEZIER")
                    if cid in _as_list(shot.get("highlight")):
                        add_outline(mesh_children(rig_root), [(f0, f1)], 0.02)
                    continue
            rig = Rig(f"CHR_{cid}_{si}", spec)
            animate(rig, (a.get("action") or "idle").lower(), f0, f1, place, p1, target_pos,
                    (L.p(L.chair[0], L.chair[1]).x, L.p(L.chair[0], L.chair[1]).y, L.chair[2]) if L.chair else None,
                    door)
            if cid in _as_list(shot.get("highlight")):
                add_outline([m for m in mesh_children(rig.root) if not m.name.startswith("head")], [(f0, f1)], 0.012)
            if shot.get("shot") == "lineup":
                white = material("lineup_label", "#e8e4dc", 0.6, emission="#e8e4dc", strength=0.6)
                text(f"label_{cid}_{si}", lineup_label(spec.get("name", cid)), place + Vector((0, 0.65, 2.3)),
                     size=0.16, mat=white)

        # police lights, lightning, flickering / failing lights
        rng_l = random.Random(f"lights-{si}")
        shot_lights(L, shot.get("lights", "normal"), f0, f1, rng_l)
        if shot.get("police"):
            for nm, col, phase in (("police_red", (1, 0.05, 0.05), 0), ("police_blue", (0.1, 0.25, 1), 1)):
                pl = outside_light(L, f"{nm}_{si}", col)
                fr, on = f0, phase
                while fr <= f1:
                    pl.data.energy = 3500 if on % 2 == 0 else 0
                    key(pl.data, "energy", fr, constant=True)
                    fr += 7
                    on += 1
                pl.data.energy = 0
                key(pl.data, "energy", f1 + 1, constant=True)
        if L.weather == "storm":
            for tsec in plan.get("thunder", []):
                tf = int(tsec * FPS) + 1
                if f0 <= tf <= f1:
                    lt = outside_light(L, f"lightning_{si}_{tf}", (0.8, 0.85, 1.0))
                    for df, en in ((-1, 0), (0, 9000), (2, 500), (4, 7000), (8, 0)):
                        lt.data.energy = en
                        key(lt.data, "energy", tf + df, constant=True)
                    if L.outside_mat:
                        es = _input(L.outside_mat.node_tree.nodes.get("Principled BSDF"), "Emission Strength")
                        if es:
                            for df, en in ((-1, 1.6), (0, 12), (3, 2), (4, 9), (9, 1.6)):
                                es.default_value = en
                                es.keyframe_insert("default_value", frame=tf + df)
                            force_constant(L.outside_mat.node_tree)

        # the door opens or shuts when someone opens / locks it in this shot
        door_act = next((x["action"] for x in appearances if x.get("action") in ("open_door", "lock_door")), None)
        if door_act and L.door_hinge:
            h = L.door_hinge
            t = f0 + int((f1 - f0) * 0.35)
            open_rot, shut_rot = math.radians(-80), 0.0
            a0, a1 = (shut_rot, open_rot) if door_act == "open_door" else (open_rot, shut_rot)
            h.rotation_euler = (0, 0, a0)
            h.keyframe_insert("rotation_euler", index=2, frame=f0)
            h.keyframe_insert("rotation_euler", index=2, frame=t)
            h.rotation_euler = (0, 0, a1)
            h.keyframe_insert("rotation_euler", index=2, frame=t + 14)

        # on-screen label: the first close look at a clue or part of the set, the clue again when it's
        # highlighted, and each person the first time we see them up close
        lab = None
        if stype in ("closeup", "overhead", "clue", "insert"):
            if focus_id in props:
                first = focus_id not in labelled
                if first or focus_id in _as_list(shot.get("highlight")):
                    lab = dict(obj=props[focus_id]["holder"], offset=Vector((0, 0, props[focus_id]["size"] * 0.12)),
                               text=props[focus_id].get("label") or focus_id.replace("_", " "))
            elif normal is not None and focus_id not in labelled and not door_people:
                lab = dict(obj=None, point=focus, offset=Vector(), text=focus_id.replace("_", " "))
        elif stype in ("character", "medium", "portrait", "low") and focus_id in positions and focus_id not in labelled \
                and (shot.get("tag") or fx.get("name_tags", False)):
            # people get a name tag only when the script asks for one (or the setting is on)
            spec = char_specs.get(focus_id, {})
            obj = actors[focus_id].root if focus_id in actors else bpy.data.objects.get(f"CHR_{focus_id}_{si}")
            if obj is not None:
                lab = dict(obj=obj, offset=Vector((0, 0, float(spec.get("height", 1.75)) * 0.55)),
                           text=re.sub(r"^(the)\s+", "", spec.get("name", focus_id), flags=re.I))
        shot_focus.append(dict(shot=si, cam=cam, f=(f0 + f1) // 2,
                               obj=(actors[focus_id].root if focus_id in actors else None),
                               point=focus + Vector((0, 0, 1.4 if focus_id in positions else 0))))
        if lab:
            labelled.add(focus_id)
            lab.update(shot=si, cam=cam, f0=f0, f1=f1)
            labels.append(lab)

        for h in _as_list(shot.get("highlight")):
            if h in props:
                props[h]["on"].append((f0, f1))
        progress("blender", 25 + 55 * (si + 1) / len(shots), f"Shot {si + 1} of {len(shots)} set up")

    # "follow" shots: the camera's aim tracks the walking person
    for target, cid, si in follow_targets:
        obj = actors[cid].root if cid in actors else bpy.data.objects.get(f"CHR_{cid}_{si}")
        if obj is None:
            continue
        h = float(char_specs.get(cid, {}).get("height", 1.75))
        for fc_path in ("location",):
            target.animation_data_clear()
        target.location = (0, 0, h * 0.7)
        c = target.constraints.new("COPY_LOCATION")
        c.target = obj
        c.use_offset = True
        cam = bpy.data.objects.get(f"CAM_{si + 1:02d}")
        if cam is not None and cam.data.dof.use_dof:
            cam.data.dof.focus_object = target
    scene["_labels"] = 0
    build.labels = labels
    build.shot_focus = shot_focus
    # Real characters get no outline (it traces eyes and nose on a real face); the reveal's red rim
    # light and red tint mark the culprit instead.

    # numbered evidence markers, shown only when the camera studies that prop
    marker_n = 0
    for pid, p in props.items():
        shots_on = [(s["start_frame"], s["end_frame"]) for s in shots
                    if s.get("focus") == pid and s.get("shot") in ("closeup", "overhead", "clue", "insert")]
        if not shots_on or not fx.get("markers", True):
            continue
        marker_n += 1
        add_evidence_marker(p, marker_n, shots_on)

    # clue outlines
    for pid, p in props.items():
        if p["on"]:
            add_outline(mesh_children(p["root"]), p["on"])

    # alarm light pulses
    for al in alarm_lights:
        for (a, b) in alarm_on or [(1, total)]:
            fr = a
            on = True
            while fr <= b:
                al.data.energy = 900 if on else 40
                al.data.keyframe_insert("energy", frame=fr)
                fr += 12
                on = not on
    return scene


def add_evidence_marker(prop, number, shots_on):
    yellow = material("evidence_yellow", "#f2c21b", 0.45)
    black = material("evidence_black", "#141414", 0.5)
    holder = prop["holder"]
    s = max(0.6, min(1.4, prop["size"] * 3))
    root = empty(f"marker_{number}", parent=holder)
    root.location = (prop["size"] * 0.9 + 0.05, -0.12, 0)
    root.rotation_euler = (0, 0, math.radians(-25))
    for side in (-1, 1):
        mesh("tent", "box", (0.09 * s, 0.004, 0.08 * s), (0, side * 0.022 * s, 0.035 * s),
             rot=(math.radians(side * 28), 0, 0), mat=yellow, parent=root)
    text("num", str(number), (0, -0.045 * s, 0.04 * s), size=0.05 * s, mat=black,
         rot=(math.radians(62), 0, 0), parent=root)
    root.scale = (0, 0, 0)
    key(root, "scale", 1, constant=True)
    for a, b in shots_on:
        root.scale = (1, 1, 1)
        key(root, "scale", a, constant=True)
        root.scale = (0, 0, 0)
        key(root, "scale", b + 1, constant=True)


def lineup_label(name):
    """'The business partner' -> 'BUSINESS\nPARTNER' so names never run into each other."""
    words = [w for w in str(name).upper().split() if w not in ("THE", "A", "AN")] or [str(name).upper()]
    lines, cur = [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > 9:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    lines.append(cur)
    return "\n".join(lines[:2])


def export_labels(scene, labels, path):
    """Where each labelled thing sits on screen (0..1, y up) at the start and end of its shot."""
    from bpy_extras.object_utils import world_to_camera_view
    out = []
    for lb in labels:
        pts = []
        span = max(1, lb["f1"] - lb["f0"] - 6)
        for fr in [lb["f0"] + 6 + round(span * i / 4) for i in range(5)]:
            scene.frame_set(fr)
            if lb.get("obj") is not None:
                p = lb["obj"].matrix_world.translation + lb["offset"]
            else:
                p = lb["point"]
            v = world_to_camera_view(scene, lb["cam"], p)
            pts.append([round(v.x, 4), round(v.y, 4)])
        if v.z > 0:
            out.append({"shot": lb["shot"], "text": lb["text"], "p0": pts[0], "p1": pts[-1], "pts": pts})
    focus = {}
    for sf in getattr(build, "shot_focus", []):
        scene.frame_set(sf["f"])
        p = sf["obj"].matrix_world.translation + Vector((0, 0, 1.4)) if sf.get("obj") is not None else sf["point"]
        v = world_to_camera_view(scene, sf["cam"], p)
        focus[str(sf["shot"])] = [round(v.x, 3), round(v.y, 3)]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"labels": out, "focus": focus}, f, indent=1)
    scene.frame_set(1)


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


# ----------------------------------------------------------------- entry

def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", default="")
    ap.add_argument("--template", default="")  # write starter set .blend files to this folder
    ap.add_argument("--out", default="")
    ap.add_argument("--mode", default="final", choices=["final", "draft", "preview"])
    ap.add_argument("--assets", default="")
    ap.add_argument("--engine", default="")   # developer override, e.g. CYCLES or BLENDER_WORKBENCH
    ap.add_argument("--save-blend", default="")
    ap.add_argument("--build-only", action="store_true")      # save an editable project, don't render
    ap.add_argument("--sound", default="")                    # narration to put on the project's timeline
    ap.add_argument("--render-existing", action="store_true") # render a saved (edited) project
    ap.add_argument("--blend", default="")
    ap.add_argument("--resume", action="store_true")          # keep frames already rendered, do the rest
    args = ap.parse_args(argv)

    if args.template:
        made = make_templates(args.template)
        emit("done", templates=made, folder=args.template)
        return

    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)

    if args.render_existing:
        render_existing(args, plan)
        return

    progress("blender", 2, f"Blender {bpy.app.version_string}: building the scene")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = build(plan, args.assets)
    engine = configure_render(scene, plan, args.mode, args.engine)
    try:
        export_labels(scene, getattr(build, "labels", []), os.path.join(os.path.dirname(os.path.abspath(args.plan)),
                                                                        "labels.json"))
    except Exception as e:
        warn(f"Labels skipped: {e}")
    if args.build_only:
        save_project(scene, args)
        return
    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.save_blend))
    progress("blender", 100, "Scene ready")

    os.makedirs(args.out, exist_ok=True)
    started = time.time()
    if args.mode == "preview":
        stills = []
        for i, shot in enumerate(plan["shots"]):
            f = (shot["start_frame"] * 1 + shot["end_frame"] * 2) // 3
            scene.frame_set(f)
            path = os.path.join(args.out, f"shot_{i + 1:02d}.png")
            scene.render.filepath = path
            bpy.ops.render.render(write_still=True)
            stills.append(path)
            progress("preview", (i + 1) / len(plan["shots"]) * 100, f"Preview {i + 1} of {len(plan['shots'])}")
        emit("done", stills=stills, engine=engine, seconds=round(time.time() - started, 1))
        return

    total = plan["total_frames"]
    resume_setup(scene, args)
    state = {"n": count_frames(args.out), "start": count_frames(args.out)}

    def on_frame(_scene, *_a):
        state["n"] += 1
        el = time.time() - started
        left = el / max(1, state["n"] - state["start"]) * (total - state["n"])
        progress("render", min(100, state["n"] / total * 100),
                 f"Rendering frame {state['n']} of {total} (about {int(left // 60)} min {int(left % 60)} s left)")

    bpy.app.handlers.render_post.append(on_frame)
    scene.render.filepath = os.path.join(args.out, "f_")
    bpy.ops.render.render(animation=True)
    emit("done", frames=total, engine=engine, seconds=round(time.time() - started, 1),
         pattern=os.path.join(args.out, "f_%04d.png"))


def count_frames(folder):
    try:
        return len([f for f in os.listdir(folder) if f.startswith("f_")])
    except OSError:
        return 0


def resume_setup(scene, args):
    """With --resume, frames that already exist are skipped, so a failed render continues."""
    scene.render.use_overwrite = not args.resume
    try:
        scene.render.use_placeholder = False
    except Exception:
        pass


def save_project(scene, args):
    """Save an editable project: narration on the timeline, textures packed inside the file."""
    scene["reelstudio_frames"] = scene.frame_end
    if args.sound and os.path.exists(args.sound):
        try:
            se = scene.sequence_editor_create()
            strips = getattr(se, "strips", None) or getattr(se, "sequences")
            strips.new_sound("Narration", os.path.abspath(args.sound), 1, 1)
        except Exception as e:
            warn(f"Narration not added to the timeline: {e}")
    try:
        scene.render.use_sequencer = False   # the timeline sound is only there to help you edit
    except Exception:
        pass
    try:
        bpy.ops.file.pack_all()
    except Exception as e:
        warn(f"Couldn't pack textures: {e}")
    scene.render.filepath = os.path.join(os.path.dirname(os.path.abspath(args.save_blend)), "frames", "f_")
    os.makedirs(os.path.dirname(os.path.abspath(args.save_blend)), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.save_blend), compress=True)
    emit("done", blend=os.path.abspath(args.save_blend), frames=scene.frame_end)


def render_existing(args, plan):
    """Render the user's edited project. Frame range and fps are forced back to the plan,
    so the picture stays in sync with the voice and captions."""
    if args.blend:
        bpy.ops.wm.open_mainfile(filepath=os.path.abspath(args.blend))
    scene = bpy.context.scene
    total = int(plan["total_frames"])
    if scene.frame_end != total or scene.frame_start != 1 or scene.render.fps != FPS:
        warn("Frame range or fps was changed in the project; resetting it to match the voiceover.")
    scene.frame_start, scene.frame_end = 1, total
    scene.render.fps = FPS
    scene.render.fps_base = 1.0
    try:
        scene.render.use_sequencer = False
    except Exception:
        pass
    set_frame_format(scene, "final")
    os.makedirs(args.out, exist_ok=True)
    scene.render.filepath = os.path.join(args.out, "f_")
    resume_setup(scene, args)
    started = time.time()
    state = {"n": count_frames(args.out), "start": count_frames(args.out)}

    def on_frame(_scene, *_a):
        state["n"] += 1
        el = time.time() - started
        left = el / max(1, state["n"] - state["start"]) * (total - state["n"])
        progress("render", min(100, state["n"] / total * 100),
                 f"Rendering frame {state['n']} of {total} (about {int(left // 60)} min {int(left % 60)} s left)")

    bpy.app.handlers.render_post.append(on_frame)
    progress("blender", 1, f"Rendering your project with {scene.render.engine}")
    bpy.ops.render.render(animation=True)
    emit("done", frames=total, engine=scene.render.engine, seconds=round(time.time() - started, 1))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        warn(traceback.format_exc())
        emit("error", message=f"Blender: {e}")
        sys.exit(1)
