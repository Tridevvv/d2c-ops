extends RefCounted

var root: Node3D
var box_mesh := BoxMesh.new()
var cylinder_mesh := CylinderMesh.new()
var sphere_mesh := SphereMesh.new()
var materials: Dictionary = {}
var batches: Dictionary = {}


func _init(scene_root: Node3D) -> void:
	root = scene_root
	box_mesh.size = Vector3.ONE
	cylinder_mesh.top_radius = 0.5
	cylinder_mesh.bottom_radius = 0.5
	cylinder_mesh.height = 1.0
	cylinder_mesh.radial_segments = 24
	sphere_mesh.radius = 0.5
	sphere_mesh.height = 1.0
	sphere_mesh.radial_segments = 24
	sphere_mesh.rings = 12


func material(color: Color, metallic := 0.16, roughness := 0.5, emission := 0.0) -> StandardMaterial3D:
	var key := "%s/%s/%s/%s" % [color.to_html(), metallic, roughness, emission]
	if materials.has(key):
		return materials[key]
	var result := StandardMaterial3D.new()
	result.albedo_color = color
	result.metallic = metallic
	result.roughness = roughness
	if emission > 0.0:
		result.emission_enabled = true
		result.emission = color
		result.emission_energy_multiplier = emission
	materials[key] = result
	return result


func mesh(parent: Node3D, shape: Mesh, mat: Material, size: Vector3, position: Vector3) -> MeshInstance3D:
	var instance := MeshInstance3D.new()
	instance.mesh = shape
	instance.material_override = mat
	instance.scale = size
	instance.position = position
	parent.add_child(instance)
	return instance


func box(parent: Node3D, mat: Material, size: Vector3, position: Vector3) -> MeshInstance3D:
	return mesh(parent, box_mesh, mat, size, position)


func cylinder(parent: Node3D, mat: Material, size: Vector3, position: Vector3) -> MeshInstance3D:
	return mesh(parent, cylinder_mesh, mat, size, position)


func sphere(parent: Node3D, mat: Material, size: Vector3, position: Vector3) -> MeshInstance3D:
	return mesh(parent, sphere_mesh, mat, size, position)


func tile(mat: Material, size: Vector3, position: Vector3, angle := 0.0) -> void:
	var key := mat.get_instance_id()
	if not batches.has(key):
		batches[key] = {"material": mat, "transforms": []}
	var basis := Basis(Vector3.UP, angle).scaled_local(size)
	batches[key]["transforms"].append(Transform3D(basis, position))


func flush() -> void:
	for item in batches.values():
		var multi := MultiMesh.new()
		multi.transform_format = MultiMesh.TRANSFORM_3D
		multi.mesh = box_mesh
		multi.instance_count = item["transforms"].size()
		for index in multi.instance_count:
			multi.set_instance_transform(index, item["transforms"][index])
		var mesh_instance := MultiMeshInstance3D.new()
		mesh_instance.multimesh = multi
		mesh_instance.material_override = item["material"]
		mesh_instance.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		root.add_child(mesh_instance)
	batches.clear()
