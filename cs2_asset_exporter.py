bl_info = {
    "name": "Cities: Skylines 2 Asset Exporter (Better FBX 2018 + Textures)",
    "author": "ChatGPT",
    "version": (1, 2, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > CS2 Export",
    "description": "Export selected meshes to CS2-ready FBX + renamed PNG textures. Uses Better FBX for FBX 2018 if available.",
    "category": "Import-Export",
}

import os
import bpy
from bpy.types import Operator, Panel, PropertyGroup
from bpy.props import (
    StringProperty,
    BoolProperty,
    EnumProperty,
    PointerProperty,
)


# --------------------------
# Helpers
# --------------------------

def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)

def sanitize_name(name: str) -> str:
    name = (name or "").strip()
    name = name.replace(" ", "_")
    return name or "CS2Asset"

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
    Handles simple node chains. Won't evaluate complex bake graphs.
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

        # Recurse through inputs
        for inp in getattr(node, "inputs", []):
            img = upstream_first_image(inp, visited_nodes)
            if img is not None:
                return img

    return None

def detect_textures_from_material(material):
    """
    Returns dict with possible keys: BaseColor, Normal, Emissive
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
    Saves a copy of the Blender image datablock as PNG to dest_path.
    Optional invert green channel (mainly for normal maps).
    """
    ensure_dir(os.path.dirname(dest_path))

    tmp = image.copy()
    try:
        # Ensure pixel data loaded
        _ = tmp.size  # touch
        if invert_green and tmp.pixels:
            # NOTE: This can be slow for big textures.
            px = list(tmp.pixels)  # RGBA float array
            for i in range(1, len(px), 4):  # G channel
                px[i] = 1.0 - px[i]
            tmp.pixels = px

        tmp.filepath_raw = dest_path
        tmp.file_format = "PNG"
        tmp.save()
    finally:
        # Remove copied datablock
        try:
            bpy.data.images.remove(tmp, do_unlink=True)
        except Exception:
            pass

def export_fbx_filtered_kwargs(filepath: str, **kwargs):
    """
    Blender FBX exporter args change across versions. Filter to supported args.
    """
    op = bpy.ops.export_scene.fbx
    allowed = set(op.get_rna_type().properties.keys())
    safe = {k: v for k, v in kwargs.items() if k in allowed}
    safe["filepath"] = filepath
    return op(**safe)

def export_better_fbx_filtered(filepath: str, settings):
    """
    Export using Better FBX Importer & Exporter if installed/enabled.
    We defensively set only properties that exist in YOUR installed build.
    """
    if not hasattr(bpy.ops, "better_export") or not hasattr(bpy.ops.better_export, "fbx"):
        raise RuntimeError("Better FBX exporter not installed/enabled (missing bpy.ops.better_export.fbx).")

    op = bpy.ops.better_export.fbx
    allowed = set(op.get_rna_type().properties.keys())

    def set_if_exists(d, key, value):
        if key in allowed:
            d[key] = value

    kwargs = {}
    set_if_exists(kwargs, "filepath", filepath)

    # selection-only flags (naming differs by versions)
    set_if_exists(kwargs, "use_selection", True)
    set_if_exists(kwargs, "selection_only", True)
    set_if_exists(kwargs, "selected_objects_only", True)
    set_if_exists(kwargs, "only_selected", True)

    # axis flags (varies)
    set_if_exists(kwargs, "axis_forward", settings.axis_forward)
    set_if_exists(kwargs, "axis_up", settings.axis_up)
    set_if_exists(kwargs, "forward_axis", settings.axis_forward)
    set_if_exists(kwargs, "up_axis", settings.axis_up)

    # scale/transform options (varies)
    set_if_exists(kwargs, "apply_unit_scale", True)
    set_if_exists(kwargs, "use_space_transform", settings.apply_transform)
    set_if_exists(kwargs, "bake_space_transform", settings.apply_transform)

    # triangulation options (varies)
    set_if_exists(kwargs, "triangulate", settings.triangulate)
    set_if_exists(kwargs, "triangulate_mesh", settings.triangulate)
    set_if_exists(kwargs, "triangulate_meshes", settings.triangulate)

    # FBX version options (varies)
    # You may need to change settings.better_fbx_version to match your Better FBX enum/value.
    version_keys = ["fbx_version", "export_version", "version", "fbx_ver"]
    for k in version_keys:
        if k in allowed:
            kwargs[k] = settings.better_fbx_version
            break

    # nice-to-have options if present
    set_if_exists(kwargs, "embed_textures", False)
    set_if_exists(kwargs, "path_mode", "AUTO")

    return op(**kwargs)


# --------------------------
# Properties
# --------------------------

class CS2ExportSettings(PropertyGroup):
    asset_name: StringProperty(
        name="Asset Name",
        description="Base name used for FBX and texture filenames",
        default="MyAsset",
    )

    export_dir: StringProperty(
        name="Export Folder",
        description="Folder where FBX and textures will be written",
        subtype="DIR_PATH",
        default="",
    )

    # Axis controls
    axis_forward: EnumProperty(
        name="Forward",
        items=[
            ('-Z', "-Z", ""),
            ('Z', "Z", ""),
            ('-Y', "-Y", ""),
            ('Y', "Y", ""),
            ('-X', "-X", ""),
            ('X', "X", ""),
        ],
        default='-Z',
    )
    axis_up: EnumProperty(
        name="Up",
        items=[
            ('Y', "Y", ""),
            ('Z', "Z", ""),
            ('X', "X", ""),
            ('-Y', "-Y", ""),
            ('-Z', "-Z", ""),
            ('-X', "-X", ""),
        ],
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

    export_textures: BoolProperty(
        name="Copy/Rename Textures",
        description="Export detected textures as PNGs renamed to CS2 suffixes.",
        default=True,
    )

    overwrite: BoolProperty(
        name="Overwrite",
        description="Overwrite existing files.",
        default=True,
    )

    invert_normal_green: BoolProperty(
        name="Invert Normal Green",
        description="Invert green channel when writing *_Normal.png. Can be slow on large textures.",
        default=False,
    )

    maskmap_hint: StringProperty(
        name="MaskMap Hint",
        description="Substring to locate MaskMap image (e.g. 'maskmap'). Blank = heuristic.",
        default="",
    )
    controlmask_hint: StringProperty(
        name="ControlMask Hint",
        description="Substring to locate ControlMask image (e.g. 'controlmask'). Blank = heuristic.",
        default="",
    )

    require_fbx_2018: BoolProperty(
        name="Require FBX 2018 (Better FBX)",
        description="Use Better FBX exporter (recommended for CS2 FBX 2018 requirement).",
        default=True,
    )

    better_fbx_version: StringProperty(
        name="Better FBX Version",
        description="FBX version value for Better FBX (must match your addon build, e.g. FBX201800).",
        default="FBX201800",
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

        asset_name = sanitize_name(s.asset_name)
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

            detected = {}
            for mat in materials:
                detected.update(detect_textures_from_material(mat))

            # Mask/Control maps
            mask_img = None
            ctrl_img = None

            if s.maskmap_hint:
                mask_img = find_image_by_name_heuristic(materials, s.maskmap_hint)
            if s.controlmask_hint:
                ctrl_img = find_image_by_name_heuristic(materials, s.controlmask_hint)

            if not mask_img or not ctrl_img:
                guess_mask, guess_ctrl = guess_maskmap_and_controlmask(materials)
                mask_img = mask_img or guess_mask
                ctrl_img = ctrl_img or guess_ctrl

            maps = [
                ("BaseColor", detected.get("BaseColor")),
                ("Normal", detected.get("Normal")),
                ("Emissive", detected.get("Emissive")),
                ("MaskMap", mask_img),
                ("ControlMask", ctrl_img),
            ]

            exported_any = False
            for suffix, img in maps:
                if not img:
                    continue

                out_path = os.path.join(export_dir, f"{asset_name}_{suffix}.png")
                if os.path.exists(out_path) and not s.overwrite:
                    self.report({'WARNING'}, f"Skipped existing: {out_path}")
                    continue

                inv_g = (suffix == "Normal") and s.invert_normal_green
                try:
                    copy_image_as_png(img, out_path, invert_green=inv_g)
                    exported_any = True
                except Exception as e:
                    self.report({'WARNING'}, f"Failed exporting {suffix} from '{img.name}': {e}")

            if not exported_any:
                self.report({'WARNING'}, "No textures exported (none detected). Ensure your materials use Image Texture nodes.")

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
        col.prop(s, "export_dir")

        layout.separator()

        box = layout.box()
        box.label(text="FBX Export")
        box.prop(s, "require_fbx_2018")
        if s.require_fbx_2018:
            box.prop(s, "better_fbx_version")
            box.label(text="If export fails, your Better FBX build may use a different version value.")

        row = layout.row(align=True)
        row.prop(s, "axis_forward")
        row.prop(s, "axis_up")

        col = layout.column(align=True)
        col.prop(s, "apply_transform")
        col.prop(s, "triangulate")

        layout.separator()

        box = layout.box()
        box.label(text="Textures")
        box.prop(s, "export_textures")
        box.prop(s, "overwrite")
        box.prop(s, "invert_normal_green")

        box2 = layout.box()
        box2.label(text="Mask/Control Detection (optional)")
        box2.prop(s, "maskmap_hint")
        box2.prop(s, "controlmask_hint")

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
