bl_info = {
    "name": "Cities: Skylines 2 Asset Exporter (Normals + MaskMap Builder)",
    "author": "Jon Cuevas @archondigital",
    "version": (1, 4, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > CS2 Export",
    "description": "Export selected meshes to CS2-ready FBX + textures. Includes CS2-safe naming, normal Y conversion, and MaskMap builder.",
    "category": "Import-Export",
}

import os
import re
import bpy
from bpy.types import Operator, Panel, PropertyGroup
from bpy.props import (
    StringProperty,
    BoolProperty,
    EnumProperty,
    PointerProperty,
    FloatProperty,
)

# --------------------------
# Helpers
# --------------------------

def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)

def sanitize_name_cs2(name: str) -> str:
    """
    CS2 importer name parser is sensitive to underscores in the *base* name.
    Keep base names alphanumeric only (no underscores/spaces).
    """
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", (name or "").strip())
    return cleaned or "CS2Asset"

def selected_mesh_objects(context):
    return [o for o in (context.selected_objects or []) if o.type == "MESH"]

def find_principled_bsdf(material):
    if not material or not material.use_nodes or not material.node_tree:
        return None
    for n in material.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    return None

def upstream_first_image(socket, visited_nodes=None):
    """
    Walk upstream from a socket and return first TEX_IMAGE image encountered.
    Works for simple graphs. Complex math chains may not resolve.
    """
    if socket is None or not getattr(socket, "is_linked", False):
        return None

    if visited_nodes is None:
        visited_nodes = set()

    for link in socket.links:
        node = link.from_node
        if node is None:
            continue
        ptr = node.as_pointer()
        if ptr in visited_nodes:
            continue
        visited_nodes.add(ptr)

        if node.type == "TEX_IMAGE" and getattr(node, "image", None) is not None:
            return node.image

        for inp in getattr(node, "inputs", []):
            img = upstream_first_image(inp, visited_nodes)
            if img is not None:
                return img

    return None

def detect_textures_from_material(material):
    """
    Returns dict with possible keys: BaseColor, Normal, Emissive
    from Principled BSDF connections.
    """
    out = {}
    bsdf = find_principled_bsdf(material)
    if not bsdf:
        return out

    base_sock = bsdf.inputs.get("Base Color")
    if base_sock:
        img = upstream_first_image(base_sock)
        if img:
            out["BaseColor"] = img

    normal_sock = bsdf.inputs.get("Normal")
    if normal_sock:
        img = upstream_first_image(normal_sock)
        if img:
            out["Normal"] = img

    emiss_sock = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
    if emiss_sock:
        img = upstream_first_image(emiss_sock)
        if img:
            out["Emissive"] = img

    return out

def find_image_by_name_heuristic(materials, include_substr: str):
    if not include_substr:
        return None
    needle = include_substr.lower()

    for mat in materials:
        if not mat or not mat.use_nodes or not mat.node_tree:
            continue
        for n in mat.node_tree.nodes:
            if n.type == "TEX_IMAGE" and getattr(n, "image", None):
                img = n.image
                hay = (img.name or "").lower()
                fp = (img.filepath or "").lower()
                if needle in hay or needle in fp:
                    return img
    return None

def guess_maskmap_and_controlmask(materials):
    mask_candidates = ["maskmap", "mask_map", "orm", "mrao", "mask"]
    ctrl_candidates = ["controlmask", "control_mask", "control", "colormask", "color_mask"]

    mask_img = None
    ctrl_img = None

    for sub in mask_candidates:
        mask_img = find_image_by_name_heuristic(materials, sub)
        if mask_img:
            break

    for sub in ctrl_candidates:
        ctrl_img = find_image_by_name_heuristic(materials, sub)
        if ctrl_img:
            break

    return mask_img, ctrl_img

def copy_image_as_png(image: bpy.types.Image, dest_path: str, invert_green: bool = False):
    """
    Saves a copy of Blender image datablock as PNG to dest_path.
    Optional invert green channel (for normal map DX->GL conversion).
    """
    ensure_dir(os.path.dirname(dest_path))

    tmp = image.copy()
    try:
        _ = tmp.size  # touch to ensure loaded

        if invert_green and tmp.pixels:
            px = list(tmp.pixels)  # RGBA float array
            for i in range(1, len(px), 4):  # G channel
                px[i] = 1.0 - px[i]
            tmp.pixels = px

        tmp.filepath_raw = dest_path
        tmp.file_format = "PNG"
        tmp.save()
    finally:
        try:
            bpy.data.images.remove(tmp, do_unlink=True)
        except Exception:
            pass

def export_fbx_filtered_kwargs(filepath: str, **kwargs):
    op = bpy.ops.export_scene.fbx
    allowed = set(op.get_rna_type().properties.keys())
    safe = {k: v for k, v in kwargs.items() if k in allowed}
    safe["filepath"] = filepath
    return op(**safe)

def _op_allowed_keys_from_doc(op):
    """
    Extract operator keyword args from docstring signature.
    Avoids get_rna_type() which can fail for some add-on operators.
    """
    doc = op.__doc__ or ""
    keys = set(re.findall(r"(\w+)\s*=", doc))
    keys.discard("INVOKE_DEFAULT")
    keys.discard("EXEC_DEFAULT")
    return keys

def export_better_fbx_filtered(filepath: str, settings):
    """
    Export using Better FBX Importer & Exporter if installed/enabled.
    Uses docstring parsing to determine supported kwargs.
    """
    if not hasattr(bpy.ops, "better_export") or not hasattr(bpy.ops.better_export, "fbx"):
        raise RuntimeError("Better FBX exporter not installed/enabled (missing bpy.ops.better_export.fbx).")

    op = bpy.ops.better_export.fbx
    allowed = _op_allowed_keys_from_doc(op)

    # Minimal fallback if signature cannot be parsed
    if not allowed:
        try:
            return op(filepath=filepath, use_selection=True)
        except TypeError:
            return op(filepath=filepath)

    kwargs = {}
    def set_if_exists(key, value):
        if key in allowed:
            kwargs[key] = value

    set_if_exists("filepath", filepath)

    # selection-only flags
    set_if_exists("use_selection", True)
    set_if_exists("selection_only", True)
    set_if_exists("selected_objects_only", True)
    set_if_exists("only_selected", True)

    # axis flags (varies by build)
    set_if_exists("axis_forward", settings.axis_forward)
    set_if_exists("axis_up", settings.axis_up)
    set_if_exists("forward_axis", settings.axis_forward)
    set_if_exists("up_axis", settings.axis_up)

    # transform/triangulate flags (varies by build)
    set_if_exists("apply_unit_scale", True)
    set_if_exists("use_space_transform", settings.apply_transform)
    set_if_exists("bake_space_transform", settings.apply_transform)

    set_if_exists("triangulate", settings.triangulate)
    set_if_exists("triangulate_mesh", settings.triangulate)
    set_if_exists("triangulate_meshes", settings.triangulate)

    # try set FBX version (varies by build)
    for k in ("fbx_version", "export_version", "version", "fbx_ver"):
        if k in allowed:
            kwargs[k] = settings.better_fbx_version
            break

    # nice-to-have if present
    set_if_exists("embed_textures", False)
    set_if_exists("path_mode", "AUTO")
    set_if_exists("use_animation", False)

    try:
        return op(**kwargs)
    except TypeError:
        # last resort
        try:
            return op(filepath=filepath, use_selection=True)
        except TypeError:
            return op(filepath=filepath)

# --------------------------
# MaskMap builder
# --------------------------

def _ensure_image_size_loaded(img: bpy.types.Image):
    try:
        _ = img.size
    except Exception:
        pass

def _grayscale_from_image(img: bpy.types.Image, target_w: int, target_h: int):
    """
    Return grayscale list length w*h in [0..1], scaling via temp copy if needed.
    """
    tmp = img.copy()
    try:
        _ensure_image_size_loaded(tmp)
        w, h = tmp.size
        if w != target_w or h != target_h:
            # scale temp copy non-destructively
            tmp.scale(target_w, target_h)

        px = list(tmp.pixels)  # RGBA floats
        gray = [0.0] * (target_w * target_h)
        # average RGB
        for i in range(target_w * target_h):
            r = px[i*4 + 0]
            g = px[i*4 + 1]
            b = px[i*4 + 2]
            gray[i] = (r + g + b) / 3.0
        return gray
    finally:
        try:
            bpy.data.images.remove(tmp, do_unlink=True)
        except Exception:
            pass

def _constant_channel(value: float, n: int):
    v = max(0.0, min(1.0, float(value)))
    return [v] * n

def _choose_maskmap_resolution(images):
    """
    Pick a reasonable target resolution from available images.
    If none exist, default to 2048.
    """
    best = None
    for img in images:
        if not img:
            continue
        _ensure_image_size_loaded(img)
        w, h = img.size
        if w <= 0 or h <= 0:
            continue
        # prefer largest square
        area = w * h
        if best is None or area > best[0]:
            best = (area, w, h)

    if best:
        return best[1], best[2]
    return 2048, 2048

def build_cs2_maskmap_from_material(material, target_path: str, settings, report_fn):
    """
    Builds CS2 MaskMap:
      R = Metallic
      G = Coat (Clearcoat)
      A = Glossiness = 1 - Roughness
    Uses socket-connected images if present; otherwise constants.
    """
    bsdf = find_principled_bsdf(material)
    if not bsdf:
        report_fn({'WARNING'}, f"MaskMap build: material '{material.name}' has no Principled BSDF; skipping build.")
        return False

    # Detect images from sockets
    metallic_sock = bsdf.inputs.get("Metallic")
    roughness_sock = bsdf.inputs.get("Roughness")
    clearcoat_sock = bsdf.inputs.get("Clearcoat")  # coat

    metallic_img = upstream_first_image(metallic_sock) if metallic_sock else None
    roughness_img = upstream_first_image(roughness_sock) if roughness_sock else None
    coat_img = upstream_first_image(clearcoat_sock) if clearcoat_sock else None

    # Determine target resolution
    tw, th = _choose_maskmap_resolution([metallic_img, roughness_img, coat_img])

    if tw != th and settings.warn_texture_square:
        report_fn({'WARNING'}, f"MaskMap build: target size {tw}x{th} is not square. CS2 generally expects square textures.")

    n = tw * th

    # Build channels
    if metallic_img:
        R = _grayscale_from_image(metallic_img, tw, th)
    else:
        R = _constant_channel(metallic_sock.default_value if metallic_sock else 0.0, n)

    if coat_img:
        G = _grayscale_from_image(coat_img, tw, th)
    else:
        G = _constant_channel(clearcoat_sock.default_value if clearcoat_sock else 0.0, n)

    if roughness_img:
        rough = _grayscale_from_image(roughness_img, tw, th)
    else:
        rough = _constant_channel(roughness_sock.default_value if roughness_sock else 0.8, n)

    # A = glossiness = 1 - roughness
    A = [max(0.0, min(1.0, 1.0 - rv)) for rv in rough]

    # Compose RGBA pixels (B unused -> 0)
    pixels = [0.0] * (n * 4)
    for i in range(n):
        pixels[i*4 + 0] = R[i]
        pixels[i*4 + 1] = G[i]
        pixels[i*4 + 2] = 0.0
        pixels[i*4 + 3] = A[i]

    # Create and save temp image
    img_name = f"{settings._tmp_prefix}_MaskMap"
    out_img = bpy.data.images.new(img_name, width=tw, height=th, alpha=True, float_buffer=True)
    try:
        out_img.pixels = pixels
        out_img.filepath_raw = target_path
        out_img.file_format = "PNG"
        out_img.save()
    finally:
        try:
            bpy.data.images.remove(out_img, do_unlink=True)
        except Exception:
            pass

    # Optional analysis / warnings (shine diagnostics)
    if settings.analyze_shine:
        # mean coat and mean gloss
        mean_coat = sum(G) / max(1, len(G))
        mean_gloss = sum(A) / max(1, len(A))

        if mean_coat > settings.coat_warn_threshold:
            report_fn({'WARNING'}, f"MaskMap analysis: average COAT (G)={mean_coat:.2f} is high; this often causes 'too shiny/wet' look.")
        if mean_gloss > settings.gloss_warn_threshold:
            report_fn({'WARNING'}, f"MaskMap analysis: average GLOSS (A)={mean_gloss:.2f} is high; this often causes 'too shiny' look (glossiness is inverse roughness).")

    return True

# --------------------------
# Properties
# --------------------------

class CS2ExportSettings(PropertyGroup):
    # internal use (safe unique temp image naming)
    _tmp_prefix: StringProperty(default="CS2TMP")

    asset_name: StringProperty(
        name="Asset Name",
        description="Base name used for FBX and texture filenames (will be sanitized for CS2).",
        default="MyAsset",
    )

    export_dir: StringProperty(
        name="Export Folder",
        description="Folder where FBX and textures will be written.",
        subtype="DIR_PATH",
        default="",
    )

    # Axis controls
    axis_forward: EnumProperty(
        name="Forward",
        items=[('-Z', "-Z", ""), ('Z', "Z", ""), ('-Y', "-Y", ""), ('Y', "Y", ""), ('-X', "-X", ""), ('X', "X", "")],
        default='-Z',
    )
    axis_up: EnumProperty(
        name="Up",
        items=[('Y', "Y", ""), ('Z', "Z", ""), ('X', "X", ""), ('-Y', "-Y", ""), ('-Z', "-Z", ""), ('-X', "-X", "")],
        default='Y',
    )

    apply_transform: BoolProperty(
        name="Apply Transform (Export)",
        description="Apply axis/unit transforms in exporter (non-destructive).",
        default=True,
    )

    triangulate: BoolProperty(
        name="Triangulate (Export)",
        description="Triangulate on export (safer for game import).",
        default=True,
    )

    # Better FBX
    require_fbx_2018: BoolProperty(
        name="Use Better FBX (FBX 2018)",
        description="Use Better FBX exporter (recommended for CS2 FBX 2018 requirement).",
        default=True,
    )
    better_fbx_version: StringProperty(
        name="Better FBX Version",
        description="FBX version value for Better FBX (must match your addon build; e.g. FBX201800).",
        default="FBX201800",
    )

    # Naming enforcement
    enforce_cs2_name: BoolProperty(
        name="Enforce CS2-safe base name",
        description="Removes underscores/spaces/non-alphanumerics from the base asset name.",
        default=True,
    )

    # Texture export
    export_textures: BoolProperty(
        name="Export Textures (PNG + rename)",
        description="Export detected textures as PNGs renamed to CS2 suffixes.",
        default=True,
    )

    overwrite: BoolProperty(
        name="Overwrite",
        description="Overwrite existing files.",
        default=True,
    )

    # Normal handling
    normal_y_mode: EnumProperty(
        name="Normal Y Mode",
        description="CS2 expects OpenGL normals. Use DirectX->OpenGL if your normal map is DirectX.",
        items=[
            ('OPENGL', "OpenGL (+Y) (no flip)", ""),
            ('DIRECTX_TO_OPENGL', "DirectX (-Y) -> OpenGL (+Y) (flip green)", ""),
        ],
        default='OPENGL',
    )

    # MaskMap build
    maskmap_mode: EnumProperty(
        name="MaskMap Mode",
        description="Copy existing MaskMap or build from Principled BSDF Metallic/Clearcoat/Roughness inputs.",
        items=[
            ('COPY', "Copy existing (by hint/heuristic)", ""),
            ('BUILD', "Build from Principled BSDF", ""),
        ],
        default='BUILD',
    )

    analyze_shine: BoolProperty(
        name="Analyze shine (warn on high Coat/Gloss)",
        description="Warn if MaskMap Coat (G) or Glossiness (A) averages are high (common shiny look cause).",
        default=True,
    )

    coat_warn_threshold: FloatProperty(
        name="Coat warn threshold",
        description="Warn if average Coat (G) exceeds this value.",
        default=0.25,
        min=0.0, max=1.0,
    )

    gloss_warn_threshold: FloatProperty(
        name="Gloss warn threshold",
        description="Warn if average Glossiness (A) exceeds this value.",
        default=0.70,
        min=0.0, max=1.0,
    )

    warn_texture_square: BoolProperty(
        name="Warn if textures not square",
        description="Warn if built MaskMap target size is not square.",
        default=True,
    )

    # Mask/Control detection hints
    maskmap_hint: StringProperty(
        name="MaskMap Hint",
        description="Substring to locate existing MaskMap image (e.g. 'maskmap'). Blank = heuristic.",
        default="",
    )
    controlmask_hint: StringProperty(
        name="ControlMask Hint",
        description="Substring to locate ControlMask image (e.g. 'controlmask'). Blank = heuristic.",
        default="",
    )

# --------------------------
# Operator
# --------------------------

class EXPORT_OT_cs2_asset(Operator):
    bl_idname = "export_scene.cs2_asset"
    bl_label = "Export CS2 Asset"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.cs2_export_settings

        export_dir = bpy.path.abspath(s.export_dir) if s.export_dir else ""
        if not export_dir:
            self.report({'ERROR'}, "Please set Export Folder.")
            return {'CANCELLED'}
        ensure_dir(export_dir)

        raw_name = s.asset_name
        asset_name = raw_name
        if s.enforce_cs2_name:
            asset_name = sanitize_name_cs2(raw_name)
            if asset_name != raw_name:
                self.report({'WARNING'}, f"Asset Name sanitized from '{raw_name}' to '{asset_name}' to avoid CS2 filename parsing errors.")

        fbx_path = os.path.join(export_dir, f"{asset_name}.fbx")

        meshes = selected_mesh_objects(context)
        if not meshes:
            self.report({'ERROR'}, "Select at least one mesh object to export.")
            return {'CANCELLED'}
        if len(meshes) > 1:
            self.report({'WARNING'}, "Multiple meshes selected. CS2 often expects a single asset mesh; consider joining if needed.")

        if os.path.exists(fbx_path) and not s.overwrite:
            self.report({'ERROR'}, f"FBX exists and Overwrite is off: {fbx_path}")
            return {'CANCELLED'}

        # -------- Export FBX --------
        try:
            if s.require_fbx_2018:
                export_better_fbx_filtered(fbx_path, s)
            else:
                export_fbx_filtered_kwargs(
                    fbx_path,
                    use_selection=True,
                    object_types={'MESH'},
                    axis_forward=s.axis_forward,
                    axis_up=s.axis_up,
                    apply_unit_scale=True,
                    use_space_transform=s.apply_transform,
                    bake_space_transform=s.apply_transform,
                    add_leaf_bones=False,
                    use_mesh_modifiers=True,
                    mesh_smooth_type='FACE',
                    use_tspace=True,
                    triangulate=s.triangulate,
                    path_mode='AUTO',
                    embed_textures=False,
                )
        except Exception as e:
            self.report({'ERROR'}, f"FBX export failed: {e}")
            return {'CANCELLED'}

        # -------- Export Textures --------
        if s.export_textures:
            materials = []
            for obj in meshes:
                for slot in obj.material_slots:
                    if slot and slot.material:
                        materials.append(slot.material)

            # Prefer unique materials
            materials = list(dict.fromkeys(materials))

            # Detect BaseColor/Normal/Emissive
            detected = {}
            for mat in materials:
                detected.update(detect_textures_from_material(mat))

            # ControlMask: keep as “find existing” (cannot be reliably derived)
            ctrl_img = None
            if s.controlmask_hint:
                ctrl_img = find_image_by_name_heuristic(materials, s.controlmask_hint)
            if not ctrl_img:
                _, guess_ctrl = guess_maskmap_and_controlmask(materials)
                ctrl_img = guess_ctrl

            # MaskMap: either copy existing OR build from material
            mask_img = None
            built_mask = False

            if s.maskmap_mode == 'COPY':
                if s.maskmap_hint:
                    mask_img = find_image_by_name_heuristic(materials, s.maskmap_hint)
                if not mask_img:
                    guess_mask, _ = guess_maskmap_and_controlmask(materials)
                    mask_img = guess_mask
            else:
                # BUILD from first material (typical asset uses one material)
                if materials:
                    out_mask_path = os.path.join(export_dir, f"{asset_name}_MaskMap.png")
                    if os.path.exists(out_mask_path) and not s.overwrite:
                        self.report({'WARNING'}, f"Skipped existing MaskMap (Overwrite off): {out_mask_path}")
                    else:
                        s._tmp_prefix = f"CS2TMP_{asset_name}"
                        built_mask = build_cs2_maskmap_from_material(materials[0], out_mask_path, s, self.report)
                else:
                    self.report({'WARNING'}, "MaskMap build requested, but no materials found on selection.")

            # Export BaseColor
            base = detected.get("BaseColor")
            if base:
                out_path = os.path.join(export_dir, f"{asset_name}_BaseColor.png")
                if not (os.path.exists(out_path) and not s.overwrite):
                    copy_image_as_png(base, out_path, invert_green=False)
            else:
                self.report({'WARNING'}, "BaseColor not detected (Principled Base Color not linked to an Image Texture).")

            # Export Normal (with optional DX->GL conversion)
            normal = detected.get("Normal")
            if normal:
                out_path = os.path.join(export_dir, f"{asset_name}_Normal.png")
                if not (os.path.exists(out_path) and not s.overwrite):
                    flip_green = (s.normal_y_mode == 'DIRECTX_TO_OPENGL')
                    copy_image_as_png(normal, out_path, invert_green=flip_green)
            else:
                self.report({'WARNING'}, "Normal not detected (Principled Normal not linked to an Image Texture).")

            # Export Emissive
            emiss = detected.get("Emissive")
            if emiss:
                out_path = os.path.join(export_dir, f"{asset_name}_Emissive.png")
                if not (os.path.exists(out_path) and not s.overwrite):
                    copy_image_as_png(emiss, out_path, invert_green=False)

            # Export ControlMask
            if ctrl_img:
                out_path = os.path.join(export_dir, f"{asset_name}_ControlMask.png")
                if not (os.path.exists(out_path) and not s.overwrite):
                    copy_image_as_png(ctrl_img, out_path, invert_green=False)
            else:
                self.report({'WARNING'}, "ControlMask not found. CS2 assets often require a valid ControlMask; provide one and use ControlMask Hint if needed.")

            # Export MaskMap if in COPY mode and found
            if s.maskmap_mode == 'COPY':
                if mask_img:
                    out_path = os.path.join(export_dir, f"{asset_name}_MaskMap.png")
                    if not (os.path.exists(out_path) and not s.overwrite):
                        copy_image_as_png(mask_img, out_path, invert_green=False)
                else:
                    self.report({'WARNING'}, "MaskMap not found (COPY mode). Consider BUILD mode to generate a baseline MaskMap.")
            else:
                if not built_mask:
                    self.report({'WARNING'}, "MaskMap BUILD did not write a file (material may not be compatible).")

        self.report({'INFO'}, f"Exported CS2 asset: {fbx_path}")
        return {'FINISHED'}

# --------------------------
# UI Panel
# --------------------------

class VIEW3D_PT_cs2_export(Panel):
    bl_label = "CS2 Export"
    bl_idname = "VIEW3D_PT_cs2_export"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "CS2 Export"

    def draw(self, context):
        layout = self.layout
        s = context.scene.cs2_export_settings

        col = layout.column(align=True)
        col.prop(s, "asset_name")
        col.prop(s, "enforce_cs2_name")
        col.prop(s, "export_dir")

        layout.separator()

        box = layout.box()
        box.label(text="FBX Export")
        box.prop(s, "require_fbx_2018")
        if s.require_fbx_2018:
            box.prop(s, "better_fbx_version")
            box.label(text="If Better FBX fails, the version value may differ in your build.")

        row = layout.row(align=True)
        row.prop(s, "axis_forward")
        row.prop(s, "axis_up")
        col = layout.column(align=True)
        col.prop(s, "apply_transform")
        col.prop(s, "triangulate")

        layout.separator()

        box = layout.box()
        box.label(text="Normals")
        box.prop(s, "normal_y_mode")
        box.label(text="If your asset looks dark/shiny due to normals, try DirectX->OpenGL.")

        layout.separator()

        box = layout.box()
        box.label(text="Textures")
        box.prop(s, "export_textures")
        box.prop(s, "overwrite")

        box = layout.box()
        box.label(text="MaskMap")
        box.prop(s, "maskmap_mode")
        if s.maskmap_mode == 'COPY':
            box.prop(s, "maskmap_hint")
        else:
            box.prop(s, "analyze_shine")
            if s.analyze_shine:
                box.prop(s, "coat_warn_threshold")
                box.prop(s, "gloss_warn_threshold")
            box.prop(s, "warn_texture_square")

        box = layout.box()
        box.label(text="ControlMask")
        box.prop(s, "controlmask_hint")

        layout.separator()
        layout.operator("export_scene.cs2_asset", icon="EXPORT")

# --------------------------
# Register
# --------------------------

classes = (
    CS2ExportSettings,
    EXPORT_OT_cs2_asset,
    VIEW3D_PT_cs2_export,
)

def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.cs2_export_settings = PointerProperty(type=CS2ExportSettings)

def unregister():
    if hasattr(bpy.types.Scene, "cs2_export_settings"):
        del bpy.types.Scene.cs2_export_settings
    for c in reversed(classes):
        bpy.utils.unregister_class(c)

if __name__ == "__main__":
    register()
