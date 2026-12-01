"""Natural-looking ground for the three combat maps (Cat Town, Willow Park, Sunny Beach), modelled in Blender
and rendered straight down as seamless tiles, plus where the upright block-outs stand on them.

Run headless:
  blender -b --factory-startup --python art/blockouts/italian_town/build_maps.py
  (MAPS=town,park,beach picks which; default all)

Writes:
  assets/env/maps/<map>.jpg   the ground tile (40 px per metre = 1 px per game unit), seamless on all sides
  assets/env/maps/maps.js     window.MAP_DATA = {<map>: {tile, img, things:[...]}} (positions in game units)

Seamless: every procedural texture samples 4D noise on a flat torus (x, y wrapped onto two circles), and any
shape that crosses an edge is also added at the opposite side, so the tile repeats with no seams.
Lighting matches the block-outs (warm sun from the south-west, cool sky), so curbs, hedges and reeds cast
the same blue-ish shadows. Game space: x east, y south, 40 units = 1 m; Blender: X = x, Y = -y.
"""
import json
import math
import os
import random
import time

import bpy
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
OUT = os.path.join(REPO, "assets", "env", "maps")
os.makedirs(OUT, exist_ok=True)
PX_PER_M = 40
S = 40  # game units per metre

SUN_DIR = Vector((0.32, 0.55, -0.78)).normalized()
SUN_COLOR, SUN_STRENGTH = (1.0, 0.82, 0.18), 1.12
SKY_COLOR, SKY_STRENGTH = (0.5, 0.58, 0.95), 0.85
SHADOW_COOL = (0.30, 0.28, 0.58)


def srgb(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c)


def lum(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


# ------------------------------------------------------------------ scene
def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            sc.render.engine = eng
            break
        except TypeError:
            pass
    sc.view_settings.view_transform = "Standard"
    sc.view_settings.look = "None"
    try:
        sc.eevee.taa_render_samples = 32
    except AttributeError:
        pass
    sun = bpy.data.lights.new("sun", "SUN")
    sun.color = SUN_COLOR
    sun.energy = SUN_STRENGTH * math.pi
    sun.angle = math.radians(2.5)
    so = bpy.data.objects.new("sun", sun)
    sc.collection.objects.link(so)
    so.rotation_euler = (-SUN_DIR).to_track_quat("Z", "Y").to_euler()
    w = bpy.data.worlds.new("sky")
    sc.world = w
    w.use_nodes = True
    bg = w.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (*SKY_COLOR, 1)
    bg.inputs["Strength"].default_value = SKY_STRENGTH
    return sc


class Mat:
    """A material whose colour comes from a little node graph, lit like the block-outs (warm lit / cool shade)."""

    def __init__(self, name, T):
        self.m = bpy.data.materials.new(name)
        self.m.use_nodes = True
        self.nt = self.m.node_tree
        self.nt.nodes.clear()
        self.T = T
        self._vec = None

    def n(self, kind, **kw):
        node = self.nt.nodes.new(kind)
        for k, v in kw.items():
            setattr(node, k, v)
        return node

    def link(self, a, b):
        self.nt.links.new(a, b)

    def val(self, v):
        n = self.n("ShaderNodeValue")
        n.outputs[0].default_value = v
        return n.outputs[0]

    def rgb(self, h):
        n = self.n("ShaderNodeRGB")
        n.outputs[0].default_value = (*srgb(h), 1)
        return n.outputs[0]

    def math(self, op, a, b=None, clamp=False):
        n = self.n("ShaderNodeMath", operation=op, use_clamp=clamp)
        for i, x in enumerate((a, b)):
            if x is None:
                continue
            if isinstance(x, (int, float)):
                n.inputs[i].default_value = x
            else:
                self.link(x, n.inputs[i])
        return n.outputs[0]

    def torus(self):
        """(vector, w) sockets: world x, y wrapped onto a flat torus of size T (distances kept, so feature
        sizes stay in metres), for 4D noise that tiles seamlessly."""
        if self._vec:
            return self._vec
        geo = self.n("ShaderNodeNewGeometry")
        sep = self.n("ShaderNodeSeparateXYZ")
        self.link(geo.outputs["Position"], sep.inputs[0])
        k = 2 * math.pi / self.T
        R = self.T / (2 * math.pi)
        a = self.math("MULTIPLY", sep.outputs[0], k)
        b = self.math("MULTIPLY", sep.outputs[1], k)
        comb = self.n("ShaderNodeCombineXYZ")
        self.link(self.math("MULTIPLY", self.math("COSINE", a), R), comb.inputs[0])
        self.link(self.math("MULTIPLY", self.math("SINE", a), R), comb.inputs[1])
        self.link(self.math("MULTIPLY", self.math("COSINE", b), R), comb.inputs[2])
        w = self.math("MULTIPLY", self.math("SINE", b), R)
        self._vec = (comb.outputs[0], w)
        return self._vec

    def noise(self, size_m, detail=3.0, rough=0.55, offset=0.0):
        v, w = self.torus()
        n = self.n("ShaderNodeTexNoise")
        n.noise_dimensions = "4D"
        self.link(v, n.inputs["Vector"])
        self.link(self.math("ADD", w, offset) if offset else w, n.inputs["W"])
        n.inputs["Scale"].default_value = 1.0 / size_m
        n.inputs["Detail"].default_value = detail
        n.inputs["Roughness"].default_value = rough
        return n.outputs["Fac"]

    def voronoi(self, size_m, feature="F1", out="Color", rand=1.0):
        v, w = self.torus()
        n = self.n("ShaderNodeTexVoronoi")
        n.voronoi_dimensions = "4D"
        n.feature = feature
        self.link(v, n.inputs["Vector"])
        self.link(w, n.inputs["W"])
        n.inputs["Scale"].default_value = 1.0 / size_m
        try:
            n.inputs["Randomness"].default_value = rand
        except KeyError:
            pass
        return n.outputs[out]

    def ramp(self, fac, stops):
        """stops: [(position, hex)]"""
        r = self.n("ShaderNodeValToRGB")
        el = r.color_ramp.elements
        while len(el) > 1:
            el.remove(el[-1])
        el[0].position, el[0].color = stops[0][0], (*srgb(stops[0][1]), 1)
        for pos, h in stops[1:]:
            e = el.new(pos)
            e.color = (*srgb(h), 1)
        self.link(fac, r.inputs["Fac"])
        return r.outputs["Color"]

    def mix(self, fac, a, b, blend="MIX"):
        n = self.n("ShaderNodeMix", data_type="RGBA", blend_type=blend)
        for i, x in ((0, fac), (6, a), (7, b)):
            if isinstance(x, (int, float)):
                n.inputs[i].default_value = x
            else:
                self.link(x, n.inputs[i])
        return n.outputs[2]

    def finish(self, base):
        """Light the base colour: two-tone (warm lit, rich cool shade) from Shader to RGB, as emission."""
        lit = Vector(SUN_COLOR) * SUN_STRENGTH * 0.78 + Vector(SKY_COLOR) * SKY_STRENGTH   # (the ground faces up)
        amb = Vector(SKY_COLOR) * SKY_STRENGTH
        diff = self.n("ShaderNodeBsdfDiffuse")
        diff.inputs["Color"].default_value = (1, 1, 1, 1)
        s2r = self.n("ShaderNodeShaderToRGB")
        bw = self.n("ShaderNodeRGBToBW")
        self.link(diff.outputs[0], s2r.inputs[0])
        self.link(s2r.outputs["Color"], bw.inputs[0])
        mr = self.n("ShaderNodeMapRange", clamp=True)
        mr.inputs["From Min"].default_value = lum(amb)
        mr.inputs["From Max"].default_value = lum(lit)
        self.link(bw.outputs[0], mr.inputs["Value"])
        warm = self.n("ShaderNodeRGB"); warm.outputs[0].default_value = (1.04, 1.0, 0.92, 1)
        lit_col = self.mix(1.0, base, warm.outputs[0], "MULTIPLY")
        grey = self.n("ShaderNodeRGB"); grey.outputs[0].default_value = (0.62, 0.62, 0.62, 1)
        dark = self.mix(1.0, base, grey.outputs[0], "MULTIPLY")
        cool = self.n("ShaderNodeRGB"); cool.outputs[0].default_value = (*SHADOW_COOL, 1)
        shade = self.mix(0.28, dark, cool.outputs[0])
        hsv = self.n("ShaderNodeHueSaturation")
        hsv.inputs["Saturation"].default_value = 1.15
        self.link(shade, hsv.inputs["Color"])
        out_col = self.mix(mr.outputs[0], hsv.outputs[0], lit_col)
        em = self.n("ShaderNodeEmission")
        self.link(out_col, em.inputs["Color"])
        out = self.n("ShaderNodeOutputMaterial")
        self.link(em.outputs[0], out.inputs["Surface"])
        return self.m


def flat(h, T):
    m = Mat("flat_" + h, T)
    return m.finish(m.rgb(h))


# ------------------------------------------------------------------ geometry helpers (game coords in, Blender out)
class Builder:
    def __init__(self, T):
        self.T = T
        self.things = []

    def obj(self, name, verts, faces, mat, z=0.0):
        me = bpy.data.meshes.new(name)
        me.from_pydata([(x, -y, zz + z) for x, y, zz in verts], [], faces)
        me.update()
        ob = bpy.data.objects.new(name, me)
        bpy.context.collection.objects.link(ob)
        ob.data.materials.append(mat)
        return ob

    def wrapped(self, fn, x0, x1, y0, y1):
        """call fn(dx, dy) for the tile copies a shape's bounds touch (so edge-crossing shapes tile)."""
        T, h = self.T, self.T / 2
        for dx in (-T, 0, T):
            for dy in (-T, 0, T):
                if x1 + dx < -h - 1 or x0 + dx > h + 1 or y1 + dy < -h - 1 or y0 + dy > h + 1:
                    continue
                fn(dx, dy)

    def plane(self, mat, z=0.0, pad=2.0):
        h = self.T / 2 + pad
        return self.obj("ground", [(-h, -h, 0), (h, -h, 0), (h, h, 0), (-h, h, 0)], [(0, 1, 2, 3)], mat, z)

    def blob(self, cx, cy, r, mat, z=0.01, n=48, wob=0.22, seed=1, h=0.0, scale_y=1.0):
        """an organic closed shape (polar noise); h > 0 makes it a raised slab with sides"""
        rnd = random.Random(seed)
        ph = [rnd.uniform(0, 6.3) for _ in range(4)]
        pts = []
        for i in range(n):
            a = i / n * 2 * math.pi
            rr = r * (1 + wob * (0.55 * math.sin(2 * a + ph[0]) + 0.3 * math.sin(3 * a + ph[1]) + 0.15 * math.sin(5 * a + ph[2])))
            pts.append((math.cos(a) * rr, math.sin(a) * rr * scale_y))

        def mk(dx, dy):
            vs = [(cx + dx + x, cy + dy + y, h) for x, y in pts]
            faces = [tuple(range(n))]
            if h > 0:
                vs += [(cx + dx + x, cy + dy + y, 0) for x, y in pts]
                faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
            self.obj("blob", vs, faces, mat, z)
        self.wrapped(mk, cx - r * 1.4, cx + r * 1.4, cy - r * 1.4 * scale_y, cy + r * 1.4 * scale_y)
        return pts

    def band(self, f, width, mat, along="x", z=0.01, steps=160, h=0.0, offset=0.0):
        """a strip that follows a periodic curve: along x: y = f(x); along y: x = f(y). offset shifts it sideways
        (for curbs / sidewalks either side). h > 0 raises it with sides."""
        T = self.T
        pts_l, pts_r = [], []
        for i in range(steps + 1):
            t = -T / 2 - 2 + (T + 4) * i / steps
            c = f(t)
            dt = 0.01
            d = (f(t + dt) - f(t - dt)) / (2 * dt)
            if along == "x":
                nx, ny = -d, 1.0
            else:
                nx, ny = 1.0, -d
            ln = math.hypot(nx, ny)
            nx, ny = nx / ln, ny / ln
            px, py = (t, c) if along == "x" else (c, t)
            px += nx * offset
            py += ny * offset
            pts_l.append((px - nx * width / 2, py - ny * width / 2))
            pts_r.append((px + nx * width / 2, py + ny * width / 2))
        lo = min(p[1 if along == "x" else 0] for p in pts_l + pts_r)
        hi = max(p[1 if along == "x" else 0] for p in pts_l + pts_r)

        def mk(dx, dy):
            n = len(pts_l)
            vs = [(x + dx, y + dy, h) for x, y in pts_l] + [(x + dx, y + dy, h) for x, y in pts_r]
            faces = [(i, i + 1, n + i + 1, n + i) for i in range(n - 1)]
            if h > 0:
                b0 = len(vs)
                vs += [(x + dx, y + dy, 0) for x, y in pts_l] + [(x + dx, y + dy, 0) for x, y in pts_r]
                faces += [(i, b0 + i, b0 + i + 1, i + 1) for i in range(n - 1)]
                faces += [(n + i, n + i + 1, b0 + n + i + 1, b0 + n + i) for i in range(n - 1)]
            self.obj("band", vs, faces, mat, z)
        if along == "x":
            self.wrapped(mk, -T / 2, T / 2, lo, hi)
        else:
            self.wrapped(mk, lo, hi, -T / 2, T / 2)

    def box(self, x, y, w, d, h, mat, z=0.0, rot=0.0):
        c, s = math.cos(rot), math.sin(rot)
        corners = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
        pts = [(x + px * c - py * s, y + px * s + py * c) for px, py in corners]

        def mk(dx, dy):
            vs = [(px + dx, py + dy, 0) for px, py in pts] + [(px + dx, py + dy, h) for px, py in pts]
            faces = [(4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
            self.obj("box", vs, faces, mat, z)
        r = max(w, d)
        self.wrapped(mk, x - r, x + r, y - r, y + r)

    def disc(self, x, y, r, mat, z=0.02, n=10, h=0.0):
        pts = [(math.cos(i / n * 2 * math.pi) * r, math.sin(i / n * 2 * math.pi) * r) for i in range(n)]

        def mk(dx, dy):
            vs = [(x + dx + px, y + dy + py, h) for px, py in pts]
            faces = [tuple(range(n))]
            if h > 0:
                vs += [(x + dx + px, y + dy + py, 0) for px, py in pts]
                faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
            self.obj("disc", vs, faces, mat, z)
        self.wrapped(mk, x - r, x + r, y - r, y + r)

    # upright things for the game (game units)
    def put(self, **o):
        o["x"] = round(o["x"] * S)
        o["y"] = round(o["y"] * S)
        self.things.append(o)


def render(sc, T, name):
    cam_d = bpy.data.cameras.new("cam")
    cam_d.type = "ORTHO"
    cam_d.ortho_scale = T
    cam_d.clip_end = 100
    cam = bpy.data.objects.new("cam", cam_d)
    sc.collection.objects.link(cam)
    cam.location = (0, 0, 40)
    cam.rotation_euler = (0, 0, 0)
    sc.camera = cam
    px = int(T * PX_PER_M)
    sc.render.resolution_x = sc.render.resolution_y = px
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "JPEG"
    sc.render.image_settings.quality = 88
    path = os.path.join(OUT, name + ".jpg")
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)
    return name + ".jpg"


# ------------------------------------------------------------------ CAT TOWN
def build_town():
    T = 85.0
    sc = reset()
    b = Builder(T)
    rnd = random.Random(7)
    # warm cobbles everywhere: Voronoi stones in three tones, darker grout, faint wear
    m = Mat("cobble", T)
    bw = m.n("ShaderNodeRGBToBW")
    m.link(m.voronoi(0.5, "F1", "Color"), bw.inputs[0])
    cell = m.math("ADD", m.math("MULTIPLY", bw.outputs[0], 0.7), m.math("MULTIPLY", m.noise(5.0, 2, 0.5), 0.3))
    tint = m.ramp(cell, [(0.25, "D3B994"), (0.45, "E0C9A3"), (0.6, "D8BE98"), (0.75, "E9D6B4"), (0.9, "CDAF88")])
    edge = m.voronoi(0.5, "DISTANCE_TO_EDGE", "Distance")
    grout = m.math("LESS_THAN", edge, 0.04)
    wear = m.ramp(m.noise(6.0, 2, 0.5), [(0.35, "FFFFFF"), (0.65, "E9E0D2")])
    base = m.mix(grout, m.mix(1.0, tint, wear, "MULTIPLY"), m.rgb("A48A68"))
    b.plane(m.finish(base))

    # the main street (Via Roma): smoother pale basalt with transverse joints, sidewalks and curbs either side
    st = Mat("street", T)
    sb = st.ramp(st.noise(1.2, 3, 0.6), [(0.0, "BDB3A4"), (0.5, "C9BFB0"), (1.0, "B2A797")])
    joints = st.voronoi(0.9, "DISTANCE_TO_EDGE", "Distance")
    st_base = st.mix(st.math("LESS_THAN", joints, 0.03), sb, st.rgb("98907F"))
    street_m = st.finish(st_base)
    walk_m = flat("E9DAC0", T)
    curb_m = flat("F2E6D2", T)
    main = lambda x: -22 + 3.2 * math.sin(2 * math.pi * x / T) + 1.2 * math.sin(4 * math.pi * x / T + 1.1)
    side = lambda y: 24 + 3.0 * math.sin(2 * math.pi * y / T + 0.7)
    alley = lambda y: -27 + 2.0 * math.sin(2 * math.pi * y / T + 2.1)
    for f, w, along in ((main, 7.0, "x"), (side, 5.6, "y"), (alley, 3.4, "y")):
        for s in (-1, 1):
            b.band(f, 1.8, walk_m, along, z=0.015, offset=s * (w / 2 + 0.9))
            b.band(f, 0.22, curb_m, along, z=0.0, h=0.16, offset=s * (w / 2 + 0.11))
        b.band(f, w, street_m, along, z=0.02)

    # the piazza: an irregular field of big travertine slabs, edged in darker stone, around the fountain
    pz = Mat("piazza", T)
    slab = pz.ramp(pz.voronoi(1.3, "F1", "Distance"), [(0.0, "F2E7D2"), (0.5, "EBDDC4"), (1.0, "F6EEDD")])
    pedge = pz.voronoi(1.3, "DISTANCE_TO_EDGE", "Distance")
    pz_base = pz.mix(pz.math("LESS_THAN", pedge, 0.045), slab, pz.rgb("C9B89A"))
    b.blob(0, 6, 15.5, flat("BFA27E", T), z=0.03, wob=0.16, seed=3)
    b.blob(0, 6, 14.6, pz.finish(pz_base), z=0.035, wob=0.16, seed=3)
    b.put(t="fountain", x=0, y=6)

    # gardens with low hedges, and planters
    grass = Mat("lawn", T)
    g = grass.ramp(grass.noise(2.5, 4, 0.6), [(0.2, "8FA43F"), (0.55, "A3B04E"), (0.85, "B8BE5C")])
    lawn_m = grass.finish(g)
    hedge_m = flat("5E7030", T)
    for gx, gy, r, sd in ((-15, 23, 6.0, 11), (17, 26, 5.0, 12), (-33, -6, 4.2, 13), (31, 9, 4.5, 14), (-4, -34, 3.8, 15)):
        pts = b.blob(gx, gy, r + 0.5, hedge_m, z=0.0, wob=0.18, seed=sd, h=0.55)
        b.blob(gx, gy, r, lawn_m, z=0.56, wob=0.18, seed=sd)
        b.put(t="blk", k="tree_round", x=gx + rnd.uniform(-1.5, 1.5), y=gy + rnd.uniform(-1, 1), s=round(rnd.uniform(1.0, 1.3), 2), w=170, h=260)
        for k in range(3):
            a = rnd.uniform(0, 6.3)
            b.put(t="bush", x=gx + math.cos(a) * r * 0.6, y=gy + math.sin(a) * r * 0.5, s=round(rnd.uniform(0.6, 0.9), 2), c=rnd.choice(["#f2d45a", "#7cc35c", "#9fd36a"]))
    soil_m = flat("7A5A3E", T)
    flower_ms = [flat(h, T) for h in ("FF7AB0", "FFD23C", "FFFFFF", "B58CFF", "FF8A5C")]
    for i in range(10):
        a = i / 10 * 2 * math.pi + 0.2
        px, py = math.cos(a) * 17.2, 6 + math.sin(a) * 16.4
        b.disc(px, py, 0.9, flat("C75F37", T), z=0.0, n=12, h=0.45)
        b.disc(px, py, 0.75, soil_m, z=0.46, n=12)
        for k in range(7):
            aa = rnd.uniform(0, 6.3); rr = rnd.uniform(0, 0.6)
            b.disc(px + math.cos(aa) * rr, py + math.sin(aa) * rr, 0.13, rnd.choice(flower_ms), z=0.48, n=6)

    # buildings: fronts along the north side of the main street (facing you), a few by the side streets
    fronts = ["townhouse_yellow_front", "trattoria_front", "townhouse_small_front", "chapel_front", "fish_shop_front",
              "townhouse_white_front", "gelateria_front", "townhouse_small_front", "townhouse_yellow_front"]
    x = -T / 2 + 4
    i = 0
    while x < T / 2 - 4:
        k = fronts[i % len(fronts)]
        if abs(x - 24) > 5 and abs(x + 27) > 4:                      # leave the side-street mouths open
            b.put(t="blk", k=k, x=x, y=main(x) - 3.5 - 2.4, w=200, h=400)
        x += rnd.uniform(9.5, 12.5)
        i += 1
    for (bx, by, k) in ((31, 32, "townhouse_white_front"), (-37, 30, "townhouse_yellow_front"), (14, -31, "trattoria_front")):
        b.put(t="blk", k=k, x=bx, y=by, w=200, h=420)
    # street furniture: lamps along the street, benches round the piazza, poplars by the alley
    for xx in range(-38, 40, 13):
        b.put(t="lamp", x=xx + 3, y=main(xx + 3) + 4.6)
    for a in (0.6, 1.6, 2.6, 3.9, 5.2):
        b.put(t="bench", x=math.cos(a) * 12.5, y=6 + math.sin(a) * 11.5)
    for yy in (-12, 6, 22):
        b.put(t="blk", k="tree_poplar", x=alley(yy) - 3.4, y=yy, s=1, w=90, h=330)
    for yy in (-6, 14):
        b.put(t="blk", k="tree_round", x=side(yy) + 4.4, y=yy, s=1.1, w=150, h=240)
    img = render(sc, T, "town")
    return {"tile": round(T * S), "img": img, "things": b.things}


# ------------------------------------------------------------------ WILLOW PARK
def build_park():
    T = 75.0
    sc = reset()
    b = Builder(T)
    rnd = random.Random(21)
    # a mottled meadow: big soft colour patches + fine grain + dry yellow patches
    m = Mat("meadow", T)
    big = m.ramp(m.noise(9.0, 2, 0.5), [(0.25, "8C9F3C"), (0.5, "9CB04A"), (0.75, "AEBB58")])
    fine = m.ramp(m.noise(0.35, 4, 0.7, offset=7.0), [(0.3, "D8D8C8"), (0.7, "FFFFFF")])
    dry = m.math("GREATER_THAN", m.noise(5.0, 3, 0.6, offset=3.0), 0.66)
    base = m.mix(dry, m.mix(1.0, big, fine, "MULTIPLY"), m.rgb("C2BE6A"))
    b.plane(m.finish(base))

    # meandering gravel paths with a soft darker border
    gv = Mat("gravel", T)
    gbase = gv.ramp(gv.noise(0.12, 4, 0.8), [(0.3, "D2BC92"), (0.6, "E2CDA4"), (0.8, "C8B088")])
    gravel_m = gv.finish(gbase)
    border_m = flat("A99468", T)
    pa = lambda x: 8 * math.sin(2 * math.pi * x / T) + 3 * math.sin(4 * math.pi * x / T + 1)
    pb = lambda y: 12 + 6 * math.sin(2 * math.pi * y / T + 2)
    for f, w, along in ((pa, 3.4, "x"), (pb, 2.8, "y")):
        b.band(f, w + 0.7, border_m, along, z=0.01)
        b.band(f, w, gravel_m, along, z=0.02)

    # ponds: bank, shallows, water, a deep middle; reeds and stones round the edge
    def pond(cx, cy, r, seed):
        b.blob(cx, cy, r + 1.6, flat("8E7A55", T), z=0.025, wob=0.2, seed=seed)
        b.blob(cx, cy, r + 0.7, flat("9FD6E0", T), z=0.03, wob=0.2, seed=seed)
        b.blob(cx, cy, r, flat("2CB0E2", T), z=0.035, wob=0.2, seed=seed)
        b.blob(cx, cy, r * 0.55, flat("1F8FD2", T), z=0.04, wob=0.25, seed=seed + 1)
        b.blob(cx, cy, r + 0.35, flat("FFFFFF", T), z=0.032, wob=0.2, seed=seed)   # a foam rim
        b.blob(cx, cy, r + 0.05, flat("2CB0E2", T), z=0.034, wob=0.2, seed=seed)
        reed_m = flat("6F8A34", T)
        for i in range(int(r * 6)):
            a = rnd.uniform(0, 6.3); rr = r + rnd.uniform(0.3, 1.3)
            b.box(cx + math.cos(a) * rr, cy + math.sin(a) * rr * 0.9, 0.09, 0.09, rnd.uniform(0.6, 1.3), reed_m)
        for i in range(int(r * 1.2)):
            a = rnd.uniform(0, 6.3); rr = r + rnd.uniform(0.9, 1.8)
            b.disc(cx + math.cos(a) * rr, cy + math.sin(a) * rr * 0.9, rnd.uniform(0.3, 0.6), flat(rnd.choice(["A9A094", "B9ADA0", "9C9086"]), T), z=0.0, n=7, h=0.25)
        for i in range(int(r * 0.5)):                                  # lily pads
            a = rnd.uniform(0, 6.3); rr = rnd.uniform(0.3, 0.8) * r
            b.disc(cx + math.cos(a) * rr, cy + math.sin(a) * rr, rnd.uniform(0.35, 0.6), flat("7FB34A", T), z=0.045, n=9)
        for i in range(8):
            a = i / 8 * 6.3 + 0.3
            b.put(t="blk", k="pampas", x=cx + math.cos(a) * (r + 2.4), y=cy + math.sin(a) * (r + 2.2), s=round(rnd.uniform(0.8, 1.1), 2), w=70, h=70)
    pond(20, -15, 9.5, 5)
    pond(-22, 18, 5.2, 9)

    # wildflower patches: lots of little flowers on the grass
    flower_ms = [flat(h, T) for h in ("FF9AC0", "FFE070", "FFFFFF", "C9A8FF", "FFB07A")]
    for cx, cy, r in ((-12, -18, 6), (26, 14, 5), (-28, -26, 4.5), (3, 26, 5), (-34, 4, 4)):
        for i in range(int(r * r * 9)):
            a = rnd.uniform(0, 6.3); rr = r * math.sqrt(rnd.random())
            b.disc(cx + math.cos(a) * rr, cy + math.sin(a) * rr * 0.8, rnd.uniform(0.07, 0.12), rnd.choice(flower_ms), z=0.05, n=5)
    # stones and a few boulders
    for i in range(26):
        x, y = rnd.uniform(-T / 2, T / 2), rnd.uniform(-T / 2, T / 2)
        b.disc(x, y, rnd.uniform(0.15, 0.5), flat(rnd.choice(["B9ADA0", "A9A094", "C8C0B4"]), T), z=0.0, n=7, h=rnd.uniform(0.08, 0.3))

    # trees in loose groves, poplars, hedges, benches by the ponds, lamps along the path, a fairy ring
    groves = [(-28, -12, 3), (30, 26, 3), (-6, -30, 2), (6, 33, 2), (-32, 30, 2), (33, -32, 2)]
    for gx, gy, n in groves:
        for i in range(n):
            b.put(t="blk", k="tree_round", x=gx + rnd.uniform(-4, 4), y=gy + rnd.uniform(-3, 3), s=round(rnd.uniform(1.0, 1.4), 2), w=170, h=270)
    for x, y in ((-36, -2), (36, 4), (0, -12), (-8, 34)):
        b.put(t="blk", k="tree_poplar", x=x, y=y, s=1, w=90, h=330)
    for x, y in ((14, -3), (-15, 25), (28, -4)):
        b.put(t="bench", x=x, y=y)
    for xx in (-30, -10, 10, 30):
        b.put(t="lamp", x=xx, y=pa(xx) + 2.6)
    for x, y, c in ((-4, 6, "#7cc35c"), (8, -6, "#9fd36a"), (-18, -6, "#f2d45a"), (34, 18, "#7cc35c")):
        b.put(t="bush", x=x, y=y, s=0.95, c=c)
    for i in range(7):
        a = i / 7 * 6.3
        b.put(t="mush", x=-14 + math.cos(a) * 1.8, y=8 + math.sin(a) * 1.0, s=round(0.8 + (i % 3) * 0.15, 2))
    img = render(sc, T, "park")
    return {"tile": round(T * S), "img": img, "things": b.things}


# ------------------------------------------------------------------ SUNNY BEACH
def build_beach():
    T = 80.0
    sc = reset()
    b = Builder(T)
    rnd = random.Random(33)
    # dry sand with soft wind ripples (bands from the wrapped y, wobbled by noise) and darker speckle
    m = Mat("sand", T)
    v, w = m.torus()
    sep = m.n("ShaderNodeSeparateXYZ")
    geo = m.n("ShaderNodeNewGeometry")
    m.link(geo.outputs["Position"], sep.inputs[0])
    wob = m.math("MULTIPLY", m.noise(3.0, 3, 0.55), 9.0)
    yk = m.math("ADD", m.math("MULTIPLY", sep.outputs[1], 2 * math.pi / T * 48), wob)   # 64 ripples per tile, wobbly
    rip = m.math("MULTIPLY", m.math("ADD", m.math("SINE", yk), 1.0), 0.5)
    sand = m.ramp(m.noise(7.0, 2, 0.5), [(0.3, "EBD3A0"), (0.6, "F2DDAE"), (0.85, "E5C996")])
    rip_col = m.ramp(rip, [(0.0, "F3EBDC"), (0.6, "FFFFFF")])
    speck = m.ramp(m.noise(0.08, 2, 0.8, offset=4.0), [(0.0, "B8A080"), (0.15, "FFFFFF")])
    base = m.mix(1.0, m.mix(1.0, sand, rip_col, "MULTIPLY"), speck, "MULTIPLY")
    b.plane(m.finish(base))

    # a winding tidal lagoon across the map: wet sand, foam lines, shallows, deep water
    shore = lambda x: -26 + 3.5 * math.sin(2 * math.pi * x / T + 0.4) + 1.6 * math.sin(6 * math.pi * x / T + 2.0)
    for wdt, h, z in ((22.0, "D9BC85", 0.01), (19.6, "C9A774", 0.012), (17.4, "FFFFFF", 0.014), (16.6, "8FDDEB", 0.016),
                      (15.0, "FFFFFF", 0.018), (14.4, "45BFE6", 0.02), (8.0, "2A9BD8", 0.022), (3.0, "1F86CC", 0.024)):
        b.band(shore, wdt, flat(h, T), "x", z=z)
    # dunes: paler mounds with marram grass
    dune_m = Mat("dune", T)
    dune_base = dune_m.ramp(dune_m.noise(1.5, 2, 0.5), [(0.3, "F4E2B8"), (0.7, "FBEBC6")])
    dmat = dune_m.finish(dune_base)
    for cx, cy, r in ((-24, 14, 7), (22, 24, 6), (-2, 34, 5), (32, -2, 5)):
        b.blob(cx, cy, r, dmat, z=0.03, wob=0.3, seed=int(cx * 7 + cy), scale_y=0.6)
        for i in range(int(r * 1.3)):
            a = rnd.uniform(0, 6.3); rr = r * math.sqrt(rnd.random()) * 0.8
            b.put(t="blk", k="pampas", x=cx + math.cos(a) * rr, y=cy + math.sin(a) * rr * 0.6, s=round(rnd.uniform(0.6, 0.95), 2), w=60, h=60)
    # tide pools with rocks
    for cx, cy, r in ((14, 4, 2.6), (-14, -4, 2.0)):
        for i in range(9):
            a = i / 9 * 6.3
            b.disc(cx + math.cos(a) * (r + 0.6), cy + math.sin(a) * (r + 0.4), rnd.uniform(0.45, 0.8), flat(rnd.choice(["9C9086", "B9ADA0"]), T), z=0.0, n=7, h=0.35)
        b.blob(cx, cy, r, flat("45BFE6", T), z=0.03, wob=0.2, seed=int(cx))
        b.blob(cx, cy, r * 0.5, flat("2A9BD8", T), z=0.035, wob=0.2, seed=int(cy))
    # driftwood, seaweed at the waterline, shells
    wood_m = flat("A88B6A", T)
    for i in range(7):
        x = rnd.uniform(-T / 2, T / 2); y = shore(x) + rnd.choice([-1, 1]) * rnd.uniform(11.5, 13)
        b.box(x, y, rnd.uniform(1.4, 2.8), 0.28, 0.25, wood_m, rot=rnd.uniform(-0.6, 0.6))
    weed_m = flat("4F6B3A", T)
    for i in range(60):
        x = rnd.uniform(-T / 2, T / 2); y = shore(x) + rnd.choice([-1, 1]) * rnd.uniform(9.8, 10.8)
        b.box(x, y, rnd.uniform(0.3, 0.7), 0.08, 0.03, weed_m, z=0.02, rot=rnd.uniform(0, 3.1))
    shell_ms = [flat(h, T) for h in ("FFF0E6", "FFD0D8", "F7E6C4")]
    for i in range(90):
        b.disc(rnd.uniform(-T / 2, T / 2), rnd.uniform(-10, T / 2), rnd.uniform(0.06, 0.12), rnd.choice(shell_ms), z=0.04, n=5)
    # a boardwalk across the dunes to the water
    plank_m = flat("C69463", T)
    for yy in range(0, 40):
        y = -T / 2 + 2 + yy * 2.0
        if abs(y - shore(26)) < 11:
            continue
        b.box(26, y, 3.0, 1.7, 0.18, plank_m)
    # upright things: palms, umbrellas (with towels baked in), rocks, barrels, crates
    towel_ms = [(flat("E5404B", T), flat("FFFFFF", T)), (flat("2BB5A5", T), flat("FFFFFF", T)), (flat("F2C230", T), flat("FFFFFF", T))]
    for (x, y, c), tm in zip(((-10, 6, "#E5404B"), (8, 18, "#2BB5A5"), (-30, 28, "#F2C230")), towel_ms):
        for k in range(6):
            b.box(x - 1.2 + k * 0.5 + 1.0, y + 1.2, 0.5, 2.4, 0.02, tm[k % 2], z=0.03, rot=-0.25)
        b.put(t="umbrella", x=x, y=y, c=c)
    for x, y in ((-18, -8), (12, -6), (36, 12), (-34, 18), (30, 34), (0, 38), (-38, -2)):
        b.put(t="palm", x=x, y=y)
    for x, y, s in ((-26, -10, 4.2), (18, -9, 3.6), (-4, 30, 2.4)):
        b.put(t="blk", k="pebbles", x=x, y=y, s=s, w=round(60 * s), h=round(16 * s))
    for x, y, k, s in ((28, 2, "prop_barrel", 1.4), (29.6, 3.4, "prop_barrel", 1.3), (27.4, 3.8, "prop_crate", 1.3)):
        b.put(t="blk", k=k, x=x, y=y, s=s, w=round(40 * s), h=round(40 * s))
    b.put(t="bench", x=22, y=8)
    img = render(sc, T, "beach")
    return {"tile": round(T * S), "img": img, "things": b.things}


BUILDERS = {"town": build_town, "park": build_park, "beach": build_beach}


def main():
    want = [w for w in os.environ.get("MAPS", "town,park,beach").split(",") if w in BUILDERS]
    path = os.path.join(OUT, "maps.js")
    data = {}
    if os.path.exists(path):
        try:
            data = json.loads(open(path, encoding="utf-8").read().split("window.MAP_DATA = ", 1)[1].rsplit(";", 1)[0])
        except (IndexError, ValueError):
            data = {}
    for k in want:
        t0 = time.time()
        data[k] = BUILDERS[k]()
        print("MAP %s: %d things, %.0fs" % (k, len(data[k]["things"]), time.time() - t0))
    with open(path, "w", encoding="utf-8") as f:
        f.write("// Generated by art/blockouts/italian_town/build_maps.py: do not edit by hand.\n"
                "// Each map: a seamless ground tile (img, `tile` game units square, centred on 0,0) and the upright\n"
                "// block-outs standing on it (things, in game units; the same kinds the game already draws).\n"
                "window.MAP_VERSION = '%d';\nwindow.MAP_DATA = %s;\n" % (int(time.time()), json.dumps(data, indent=1)))


main()
