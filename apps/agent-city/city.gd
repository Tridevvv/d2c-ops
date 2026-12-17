extends Node3D

const Geometry = preload("res://city_geometry.gd")
const DISTRICTS = {
	"supervisor": {"position": Vector3(-31, 0, -7), "height": 16.5, "color": "#64f7d6"},
	"shopify": {"position": Vector3(-10, 0, -25), "height": 9.0, "color": "#a6ec86"},
	"backend": {"position": Vector3(-13, 0, 20), "height": 14.0, "color": "#82b2ff"},
	"order": {"position": Vector3(15, 0, -10), "height": 8.0, "color": "#ffc186"},
	"support": {"position": Vector3(6, 0, 16), "height": 11.0, "color": "#72d8ff"},
	"web": {"position": Vector3(29, 0, -27), "height": 12.0, "color": "#d5a0ff"},
	"mobile": {"position": Vector3(30, 0, -5), "height": 8.5, "color": "#75d7ff"},
	"operator": {"position": Vector3(31, 0, 17), "height": 10.0, "color": "#e8a1df"},
}
const ROUTES = [
	["supervisor", "web"], ["web", "supervisor"],
	["supervisor", "shopify"], ["supervisor", "backend"], ["shopify", "order"],
	["backend", "order"], ["order", "operator"], ["shopify", "support"],
	["support", "operator"], ["support", "supervisor"], ["supervisor", "order"], ["order", "support"],
	["supervisor", "mobile"], ["mobile", "supervisor"], ["mobile", "backend"], ["backend", "mobile"],
]

var geometry: RefCounted
var camera: Camera3D
var environment: Environment
var fill_light: DirectionalLight3D
var floor_material: StandardMaterial3D
var pavement_material: StandardMaterial3D
var pavement_dark_material: StandardMaterial3D
var street_material: StandardMaterial3D
var route_signal: StandardMaterial3D
var district_beacons: Dictionary = {}
var roads: Dictionary = {}
var couriers: Array[Dictionary] = []
var bridge
var focus := Vector3(0, 4.0, 0)
var camera_focus := focus
var camera_target := Vector3.ZERO
var district_view := false
var yaw := 0.47
var pitch := 0.34
var zoom := 1.0
var dragging := false
var press_position := Vector2.ZERO
var last_camera_command := -1
var frame_accumulator := 0.0
var ready_sent := false
var reduced_motion := false
var worker_states: Dictionary = {}
var carrier_state: Array = []
var last_palette: Dictionary = {}


func _ready() -> void:
	geometry = Geometry.new(self)
	build_lighting()
	build_city()
	for district in DISTRICTS:
		build_district(district)
	for route in ROUTES:
		build_route(route[0], route[1])
	for _index in 2:
		couriers.append(build_courier())
	geometry.flush()
	camera = Camera3D.new()
	camera.projection = Camera3D.PROJECTION_PERSPECTIVE
	camera.fov = 48.0
	camera.near = 0.1
	camera.far = 600.0
	add_child(camera)
	camera.current = true
	reset_camera()
	camera.position = camera_target
	camera_focus = focus
	camera.look_at(camera_focus, Vector3.UP)
	get_viewport().size_changed.connect(update_camera)
	if OS.has_feature("web"):
		Engine.max_fps = 45
		bridge = JavaScriptBridge.get_interface("d2cCityBridge")


func mat(hex_color: String, metal := 0.16, rough := 0.5, emission := 0.0) -> StandardMaterial3D:
	return geometry.material(Color(hex_color), metal, rough, emission)


func build_lighting() -> void:
	environment = Environment.new()
	environment.background_mode = Environment.BG_COLOR
	environment.background_color = Color("#060d1b")
	environment.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	environment.ambient_light_color = Color("#a6c5ff")
	environment.ambient_light_energy = 0.70
	environment.fog_enabled = true
	environment.fog_light_color = Color("#253b50")
	environment.fog_density = 0.0035
	var world := WorldEnvironment.new()
	world.environment = environment
	add_child(world)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-52, -28, 0)
	sun.light_color = Color("#ffe0bc")
	sun.light_energy = 1.15
	sun.shadow_enabled = true
	sun.directional_shadow_max_distance = 160.0
	add_child(sun)
	fill_light = DirectionalLight3D.new()
	fill_light.rotation_degrees = Vector3(-32, 132, 0)
	fill_light.light_color = Color("#64f7d6")
	fill_light.light_energy = 0.38
	add_child(fill_light)


func build_city() -> void:
	floor_material = StandardMaterial3D.new()
	floor_material.albedo_color = Color("#263a50")
	floor_material.roughness = 0.85
	street_material = StandardMaterial3D.new()
	street_material.albedo_color = Color("#14263b")
	street_material.roughness = 0.75
	route_signal = StandardMaterial3D.new()
	route_signal.albedo_color = Color("#64f7d6")
	route_signal.emission_enabled = true
	route_signal.emission = Color("#64f7d6")
	route_signal.emission_energy_multiplier = 0.65
	var water := mat("#0c203b", 0.56, 0.24)
	var rim := mat("#162c46", 0.34)
	pavement_material = mat("#23384d", 0.14, 0.82)
	pavement_dark_material = mat("#203248", 0.14, 0.82)
	var window_blue := mat("#82ceff", 0.18, 0.32, 0.45)
	var window_gold := mat("#ffd18f", 0.16, 0.35, 0.35)
	var dark_window := mat("#11273d", 0.43, 0.28)
	var roof := mat("#111c30", 0.27, 0.4)
	var skyline_materials := [mat("#253b57", 0.28), mat("#35576b", 0.25), mat("#3e456c", 0.25)]
	geometry.box(self, water, Vector3(260, 1, 260), Vector3(0, -4.0, 0))
	geometry.box(self, rim, Vector3(120, 2.5, 96), Vector3(0, -2.3, 0))
	geometry.box(self, floor_material, Vector3(110, 0.9, 86), Vector3(0, -0.5, 0))
	for x in range(-48, 49, 8):
		for z in range(-36, 37, 8):
			geometry.tile(pavement_material if (x + z) % 3 == 0 else pavement_dark_material,
				Vector3(7.93, 0.06, 7.93), Vector3(x, 0.015, z))
	for side in [-1, 1]:
		geometry.tile(window_blue, Vector3(116, 0.09, 0.12), Vector3(0, -1.0, side * 46.9))
		geometry.tile(window_blue, Vector3(0.12, 0.09, 92), Vector3(side * 58.7, -1.0, 0))
	# The perimeter is a lightweight instanced skyline, leaving an interactive central district.
	for x in range(-60, 61, 8):
		for z in range(-48, 50, 8):
			if abs(x) < 44 and abs(z) < 37:
				continue
			var variation: float = absf(sin(x * 1.41 + z * 0.63))
			var height: float = 2.0 + variation * (30.0 if z < -30 else 7.0 if z < 20 else 1.8)
			var width: float = 3.2 + absf(cos(x * 0.71 - z)) * 2.5
			var depth: float = 3.6 + variation * 2.0
			var exterior: StandardMaterial3D = skyline_materials[int(variation * 2.9)]
			geometry.tile(rim, Vector3(width + 0.7, 0.25, depth + 0.7), Vector3(x, -0.95, z))
			geometry.tile(exterior, Vector3(width, height, depth), Vector3(x, height / 2.0 - 0.9, z))
			geometry.tile(dark_window, Vector3(width * 0.78, height * 0.88, 0.1), Vector3(x, height / 2.0 - 0.9, z + depth / 2.0 + 0.02))
			geometry.tile(roof, Vector3(width + 0.14, 0.22, depth + 0.14), Vector3(x, height - 0.8, z))
			geometry.tile(exterior, Vector3(width * 0.51, 0.7, depth * 0.5), Vector3(x, height - 0.35, z))
			for level in range(1, int(height), 2):
				var lit: StandardMaterial3D = window_gold if sin(level + x) > 0.55 else window_blue
				for pane in [-1, 0, 1]:
					if cos(x + level * 0.45 + pane * 1.8) > -0.6:
						geometry.tile(lit, Vector3(width * 0.17, 0.33, 0.09),
							Vector3(x + pane * width * 0.25, level - 0.25, z + depth / 2.0 + 0.08))
				geometry.tile(lit, Vector3(0.09, 0.14, depth * 0.62), Vector3(x + width / 2.0, level - 0.25, z))
			if height > 15.0:
				geometry.tile(roof, Vector3(0.13, 1.8, 0.13), Vector3(x, height + 0.2, z))
				geometry.tile(window_gold, Vector3(0.25, 0.18, 0.25), Vector3(x, height + 1.1, z))
	# Street furniture makes distance and scale readable from the lower camera.
	var pole := mat("#40556b", 0.35, 0.55)
	var lamp := mat("#c4ebff", 0.12, 0.4, 0.85)
	for x in range(-40, 41, 10):
		for z in [-35, 35]:
			geometry.tile(pole, Vector3(0.14, 2.9, 0.14), Vector3(x, 1.45, z))
			geometry.tile(lamp, Vector3(0.48, 0.18, 0.48), Vector3(x, 2.95, z))
	for location in [Vector3(-33, 0, -24), Vector3(-30, 0, 23), Vector3(5, 0, 30),
			Vector3(26, 0, -27), Vector3(35, 0, -3), Vector3(-24, 0, 34)]:
		build_park(location)


func build_park(location: Vector3) -> void:
	var soil := mat("#193e40", 0.03, 0.85)
	var foliage := mat("#318c71", 0.04, 0.74)
	var trunk := mat("#684d38", 0.0, 0.8)
	var stone := mat("#667e91", 0.06, 0.72)
	geometry.tile(stone, Vector3(5.4, 0.28, 3.6), location + Vector3(0, 0.17, 0))
	geometry.tile(soil, Vector3(4.8, 0.13, 3.0), location + Vector3(0, 0.36, 0))
	for offset in [-1.6, 0.0, 1.6]:
		geometry.cylinder(self, trunk, Vector3(0.22, 0.85, 0.22), location + Vector3(offset, 0.92, 0))
		geometry.sphere(self, foliage, Vector3(1.48, 1.65, 1.48), location + Vector3(offset, 1.72, 0))


func build_district(id: String) -> void:
	var definition: Dictionary = DISTRICTS[id]
	var station := Node3D.new()
	station.name = id.capitalize()
	station.position = definition["position"]
	add_child(station)
	var frame := mat("#94aabd", 0.44, 0.32)
	var base := mat("#2c435c", 0.28)
	var dark := mat("#182d45", 0.24)
	var glass := mat("#32647e", 0.48, 0.25)
	var warm := mat("#ffd18f", 0.18, 0.35, 0.45)
	var accent := mat(definition["color"], 0.18, 0.32, 0.42)
	var beacon := StandardMaterial3D.new()
	beacon.albedo_color = Color(definition["color"])
	beacon.emission_enabled = true
	beacon.emission = beacon.albedo_color
	beacon.emission_energy_multiplier = 0.36
	district_beacons[id] = beacon
	geometry.box(station, dark, Vector3(11.8, 0.36, 10.8), Vector3(0, 0.18, 0))
	geometry.box(station, base, Vector3(10.8, 0.35, 9.7), Vector3(0, 0.5, 0))
	for side in [-1, 1]:
		geometry.box(station, accent, Vector3(0.09, 0.09, 9.1), Vector3(side * 5.25, 0.7, 0))
		geometry.cylinder(station, frame, Vector3(0.52, 0.76, 0.52), Vector3(side * 4.7, 1.0, 4.1))
		geometry.sphere(station, beacon, Vector3(0.6, 0.6, 0.6), Vector3(side * 4.7, 1.68, 4.1))
	if id == "supervisor":
		geometry.box(station, base, Vector3(7.5, 3.4, 6.0), Vector3(0, 2.35, -0.15))
		geometry.cylinder(station, glass, Vector3(4.3, 10.4, 4.3), Vector3(0, 8.15, -0.3))
		for floor_index in 7:
			geometry.cylinder(station, frame, Vector3(4.65, 0.24, 4.65), Vector3(0, 4.3 + floor_index * 1.35, -0.3))
			geometry.box(station, accent, Vector3(0.8, 0.7, 0.12), Vector3(0, 4.6 + floor_index * 1.35, 1.9))
		geometry.cylinder(station, frame, Vector3(6.25, 1.35, 6.25), Vector3(0, 13.8, -0.3))
		geometry.cylinder(station, accent, Vector3(6.4, 0.13, 6.4), Vector3(0, 14.53, -0.3))
		geometry.cylinder(station, dark, Vector3(3.2, 1.0, 3.2), Vector3(0, 15.09, -0.3))
		geometry.cylinder(station, frame, Vector3(0.16, 1.5, 0.16), Vector3(0, 16.2, -0.3))
		geometry.sphere(station, beacon, Vector3(0.48, 0.48, 0.48), Vector3(0, 17.05, -0.3))
	elif id == "shopify":
		geometry.box(station, glass, Vector3(8.5, 4.2, 6.5), Vector3(0, 2.9, -0.4))
		geometry.box(station, frame, Vector3(8.8, 0.38, 6.8), Vector3(0, 5.2, -0.4))
		geometry.sphere(station, mat("#407d5d", 0.15, 0.3), Vector3(8.4, 3.0, 6.4), Vector3(0, 5.36, -0.4))
		for pane in range(-3, 4):
			geometry.box(station, warm, Vector3(0.81, 2.85, 0.14), Vector3(pane * 1.10, 2.68, 2.91))
			geometry.box(station, frame, Vector3(0.12, 3.1, 0.25), Vector3(pane * 1.10 + 0.5, 2.71, 2.93))
		geometry.box(station, accent, Vector3(8.3, 0.14, 0.14), Vector3(0, 4.8, 2.93))
		geometry.box(station, dark, Vector3(2.3, 0.35, 1.6), Vector3(0, 0.85, 3.6))
	elif id == "backend":
		for side in [-1, 1]:
			var height: float = 8.8 if side == -1 else 12.1
			geometry.box(station, mat("#2b4a77", 0.4, 0.28), Vector3(3.5, height, 5.0), Vector3(side * 2.35, height / 2.0 + 0.7, -0.3))
			geometry.box(station, frame, Vector3(3.8, 0.35, 5.25), Vector3(side * 2.35, height + 0.88, -0.3))
			for level in range(2, int(height), 1):
				geometry.box(station, accent, Vector3(2.85, 0.19, 0.11), Vector3(side * 2.35, level + 0.45, 2.25))
				geometry.box(station, frame, Vector3(2.99, 0.11, 0.14), Vector3(side * 2.35, level + 0.24, 2.3))
			geometry.cylinder(station, frame, Vector3(0.14, 1.25, 0.14), Vector3(side * 2.35, height + 1.6, -0.3))
		geometry.box(station, dark, Vector3(2.1, 4.25, 4.7), Vector3(0, 2.9, -0.3))
		geometry.box(station, frame, Vector3(5.15, 0.28, 2.2), Vector3(0, 7.0, -0.3))
		geometry.box(station, accent, Vector3(4.8, 0.1, 0.08), Vector3(0, 7.15, 0.84))
	elif id == "order":
		geometry.box(station, mat("#796353", 0.14, 0.5), Vector3(8.8, 4.3, 6.0), Vector3(0, 2.85, -0.5))
		geometry.box(station, frame, Vector3(9.0, 0.7, 6.2), Vector3(0, 5.32, -0.5))
		for bay in [-1, 0, 1]:
			geometry.box(station, dark, Vector3(2.03, 2.25, 0.14), Vector3(bay * 2.8, 2.0, 2.57))
			for slat in 5:
				geometry.box(station, frame, Vector3(1.83, 0.07, 0.1), Vector3(bay * 2.8, 1.1 + slat * 0.37, 2.67))
			geometry.box(station, accent, Vector3(2.1, 0.13, 0.14), Vector3(bay * 2.8, 4.28, 2.58))
			geometry.box(station, warm, Vector3(0.7, 0.6, 0.7), Vector3(bay * 2.8, 1.05, 3.5))
		geometry.box(station, base, Vector3(8.1, 0.25, 1.35), Vector3(0, 0.84, 3.25))
	elif id == "web":
		geometry.box(station, glass, Vector3(8.0, 9.0, 6.5), Vector3(0, 5.2, -0.25))
		for level in range(2, 10):
			geometry.box(station, accent, Vector3(7.8, 0.15, 0.2), Vector3(0, level, 3.05))
		geometry.box(station, frame, Vector3(8.5, 0.5, 7.0), Vector3(0, 9.9, -0.25))
		geometry.box(station, accent, Vector3(4.5, 2.3, 0.35), Vector3(0, 11.1, 0))
	elif id == "mobile":
		var android_screen := mat("#8fe69a", 0.12, 0.3, 0.45)
		var ios_screen := mat("#8fbaff", 0.12, 0.3, 0.45)
		for side in [-1, 1]:
			var center := Vector3(side * 2.05, 3.55, 0.3)
			geometry.box(station, frame, Vector3(2.45, 5.4, 0.55), center)
			geometry.box(station, dark, Vector3(2.12, 4.94, 0.15), center + Vector3(0, 0, 0.34))
			var screen: StandardMaterial3D = android_screen if side == -1 else ios_screen
			geometry.box(station, screen, Vector3(1.78, 3.6, 0.08), center + Vector3(0, 0.08, 0.45))
			geometry.box(station, accent, Vector3(0.65, 0.08, 0.08), center + Vector3(0, 2.0, 0.45))
			geometry.sphere(station, frame, Vector3(0.22, 0.22, 0.12), center + Vector3(0, -2.42, 0.46))
	elif id == "support":
		geometry.box(station, glass, Vector3(7.7, 7.9, 6.0), Vector3(0, 4.65, -0.3))
		for floor_index in range(2, 8):
			geometry.box(station, frame, Vector3(7.9, 0.16, 6.15), Vector3(0, floor_index, -0.3))
			for pane in [-1, 0, 1]:
				geometry.box(station, accent, Vector3(1.8, 0.48, 0.1), Vector3(pane * 2.4, floor_index + 0.49, 2.75))
		geometry.box(station, frame, Vector3(8.1, 0.42, 6.4), Vector3(0, 8.8, -0.3))
		geometry.box(station, accent, Vector3(3.8, 2.0, 0.38), Vector3(0, 9.9, 0.4))
		geometry.box(station, dark, Vector3(2.7, 0.18, 0.4), Vector3(0, 10.22, 0.59))
		geometry.box(station, dark, Vector3(1.8, 0.18, 0.4), Vector3(-0.42, 9.75, 0.59))
	else:
		geometry.cylinder(station, mat("#795a82", 0.16, 0.44), Vector3(7.9, 4.8, 7.1), Vector3(0, 3.1, -0.4))
		geometry.cylinder(station, accent, Vector3(8.05, 0.15, 7.25), Vector3(0, 5.58, -0.4))
		geometry.sphere(station, mat("#ae82b5", 0.2, 0.3), Vector3(6.6, 4.75, 6.1), Vector3(0, 6.35, -0.4))
		for column in 8:
			var angle: float = column * TAU / 8.0
			geometry.cylinder(station, frame, Vector3(0.18, 4.75, 0.18), Vector3(sin(angle) * 3.8, 3.1, cos(angle) * 3.42 - 0.4))
		geometry.box(station, accent, Vector3(1.6, 2.4, 0.2), Vector3(0, 2.1, 3.2))
		geometry.cylinder(station, frame, Vector3(0.14, 1.7, 0.14), Vector3(0, 9.1, -0.4))
		geometry.sphere(station, beacon, Vector3(0.48, 0.48, 0.48), Vector3(0, 10.0, -0.4))
	var hitbox := StaticBody3D.new()
	hitbox.set_meta("district", id)
	hitbox.position = Vector3(0, float(definition["height"]) / 2, 0)
	var collision := CollisionShape3D.new()
	var shape := BoxShape3D.new()
	shape.size = Vector3(10, float(definition["height"]), 9)
	collision.shape = shape
	hitbox.add_child(collision)
	station.add_child(hitbox)


func address(id: String) -> Vector3:
	return DISTRICTS[id]["position"] + Vector3(0, 0.23, 5.2)


func route_key(from: String, to: String) -> String:
	return "%s/%s" % [from, to]


func build_route(from: String, to: String) -> void:
	var start := address(from)
	var end := address(to)
	var offset := (end.x - start.x) * 0.42
	var curve := Curve3D.new()
	curve.bake_interval = 0.35
	curve.add_point(start, Vector3.ZERO, Vector3(offset, 0, 0))
	curve.add_point(end, Vector3(-offset, 0, 0), Vector3.ZERO)
	var border: StandardMaterial3D = geometry.material(Color("#52667d"), 0.07, 0.7)
	ribbon(curve, 3.25, 0.09, border)
	ribbon(curve, 2.9, 0.12, street_material)
	var highlight := ribbon(curve, 3.45, 0.105, route_signal)
	highlight.visible = false
	roads[route_key(from, to)] = {"curve": curve, "highlight": highlight}
	var dash: StandardMaterial3D = geometry.material(Color("#c7d8ec"), 0.07, 0.68, 0.16)
	var length := curve.get_baked_length()
	for index in range(1, int(length / 2.65)):
		var distance: float = index * 2.65
		var point := curve.sample_baked(distance)
		var heading := curve.sample_baked(minf(length, distance + 0.2)) - point
		if heading.length_squared() > 0.0001:
			geometry.tile(dash, Vector3(0.075, 0.025, 0.8), Vector3(point.x, 0.15, point.z), atan2(heading.x, heading.z))


func ribbon(curve: Curve3D, width: float, y: float, material: Material) -> MeshInstance3D:
	var vertices := PackedVector3Array()
	var normals := PackedVector3Array()
	var indices := PackedInt32Array()
	var length := curve.get_baked_length()
	for index in range(41):
		var distance: float = length * index / 40.0
		var point := curve.sample_baked(distance)
		var tangent := curve.sample_baked(minf(distance + 0.15, length)) - curve.sample_baked(maxf(distance - 0.15, 0.0))
		var side := Vector3(-tangent.z, 0, tangent.x).normalized() * width / 2.0
		vertices.append(Vector3(point.x + side.x, y, point.z + side.z))
		vertices.append(Vector3(point.x - side.x, y, point.z - side.z))
		normals.push_back(Vector3.UP)
		normals.push_back(Vector3.UP)
		if index > 0:
			var n := index * 2
			indices.append_array(PackedInt32Array([n - 2, n - 1, n, n - 1, n + 1, n]))
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = vertices
	arrays[Mesh.ARRAY_NORMAL] = normals
	arrays[Mesh.ARRAY_INDEX] = indices
	var surface := ArrayMesh.new()
	surface.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	var instance := MeshInstance3D.new()
	instance.mesh = surface
	instance.material_override = material
	instance.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(instance)
	return instance


func build_courier() -> Dictionary:
	var robot := Node3D.new()
	add_child(robot)
	robot.scale = Vector3.ONE * 1.55
	var body := Node3D.new()
	robot.add_child(body)
	var armor := mat("#234858", 0.44, 0.37)
	var metal := mat("#a6c4d4", 0.45, 0.3)
	var visor := mat("#132b3c", 0.46, 0.25)
	var led := mat("#70f6df", 0.18, 0.27, 0.75)
	var cargo := mat("#eaad61", 0.18, 0.47)
	geometry.box(body, armor, Vector3(0.72, 0.8, 0.48), Vector3(0, 1.45, 0))
	geometry.sphere(body, metal, Vector3(0.76, 0.69, 0.72), Vector3(0, 2.12, 0))
	geometry.sphere(body, visor, Vector3(0.63, 0.32, 0.4), Vector3(0, 2.12, -0.23))
	geometry.box(body, led, Vector3(0.38, 0.045, 0.08), Vector3(0, 2.15, -0.43))
	geometry.box(body, cargo, Vector3(0.56, 0.44, 0.49), Vector3(0, 1.39, -0.48))
	geometry.box(body, led, Vector3(0.4, 0.07, 0.06), Vector3(0, 1.4, -0.75))
	var legs: Array[Node3D] = []
	for side in [-1, 1]:
		var leg := Node3D.new()
		leg.position = Vector3(side * 0.21, 1.02, 0)
		body.add_child(leg)
		geometry.box(leg, armor, Vector3(0.24, 0.53, 0.3), Vector3(0, -0.25, 0))
		geometry.box(leg, metal, Vector3(0.27, 0.42, 0.25), Vector3(0, -0.72, 0))
		geometry.box(leg, visor, Vector3(0.3, 0.18, 0.46), Vector3(0, -0.99, -0.08))
		legs.append(leg)
		geometry.box(body, metal, Vector3(0.2, 0.62, 0.24), Vector3(side * 0.46, 1.42, -0.17))
	robot.visible = false
	return {"root": robot, "body": body, "legs": legs}


func reset_camera() -> void:
	district_view = false
	focus = Vector3(0, 4.0, -2)
	yaw = 0.22
	pitch = 0.34
	zoom = 1.0
	update_camera()


func update_camera() -> void:
	var aspect: float = get_viewport().get_visible_rect().size.aspect()
	var distance: float = (23.0 if district_view else 98.0) / zoom
	if district_view:
		distance *= maxf(1.0, 0.85 / maxf(aspect, 0.35))
	else:
		distance *= maxf(1.0, 1.25 / maxf(aspect, 0.35))
	camera_target = focus + Vector3(sin(yaw) * cos(pitch), sin(pitch), cos(yaw) * cos(pitch)) * distance


func camera_action(action: String) -> void:
	if action.begins_with("district:"):
		var id := action.trim_prefix("district:")
		if DISTRICTS.has(id):
			district_view = true
			focus = DISTRICTS[id]["position"] + Vector3(0, 4.0, 0)
			yaw = 0.06
			pitch = 0.14
			zoom = 1.0
	else:
		match action:
			"reset":
				reset_camera()
			"closer":
				zoom = minf(1.5, zoom * 1.15)
			"farther":
				zoom = maxf(0.65, zoom / 1.15)
			"overview":
				district_view = false
				focus = Vector3(0, 4.0, 0)
				yaw = 0.22
				pitch = 0.72
				zoom = 0.88
	update_camera()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		if event.button_index == MOUSE_BUTTON_WHEEL_UP and event.pressed:
			camera_action("closer")
		elif event.button_index == MOUSE_BUTTON_WHEEL_DOWN and event.pressed:
			camera_action("farther")
		elif event.button_index == MOUSE_BUTTON_LEFT:
			if event.pressed:
				dragging = true
				press_position = event.position
			else:
				dragging = false
				if event.position.distance_to(press_position) < 6:
					select_district(event.position)
	elif event is InputEventMouseMotion and dragging:
		yaw -= event.relative.x * 0.006
		pitch = clampf(pitch - event.relative.y * 0.005, 0.12, 1.12)
		update_camera()


func select_district(point: Vector2) -> void:
	var origin := camera.project_ray_origin(point)
	var direction := camera.project_ray_normal(point)
	var query := PhysicsRayQueryParameters3D.create(origin, origin + direction * 300.0)
	var hit := get_world_3d().direct_space_state.intersect_ray(query)
	if not hit.is_empty() and hit["collider"].has_meta("district"):
		emit_message({"kind": "district", "id": hit["collider"].get_meta("district")})


func read_state() -> void:
	if bridge == null:
		return
	var raw: String = bridge.pullState()
	if raw.is_empty():
		return
	var state = JSON.parse_string(raw)
	if not state is Dictionary:
		return
	reduced_motion = state.get("reduced", false)
	worker_states = state.get("workers", {})
	carrier_state = state.get("couriers", [])
	var palette: Dictionary = state.get("palette", {})
	if not palette.is_empty() and palette != last_palette:
		last_palette = palette
		environment.background_color = Color(palette.get("background", "#060d1b"))
		floor_material.albedo_color = Color(palette.get("ground", "#142639"))
		pavement_material.albedo_color = Color(palette.get("tile", "#233849"))
		pavement_dark_material.albedo_color = pavement_material.albedo_color.darkened(0.10)
		street_material.albedo_color = Color(palette.get("street", "#101d2e"))
		route_signal.albedo_color = Color(palette.get("accent", "#64f7d6"))
		route_signal.emission = route_signal.albedo_color
		fill_light.light_color = route_signal.albedo_color
	var command: Dictionary = state.get("command", {})
	var command_id: int = int(command.get("id", -1))
	if command_id != last_camera_command:
		last_camera_command = command_id
		camera_action(command.get("action", ""))


func update_workers() -> void:
	for id in district_beacons:
		var beacon: StandardMaterial3D = district_beacons[id]
		var state: String = worker_states.get(id, "idle")
		if state == "working":
			beacon.emission_energy_multiplier = 1.35 if reduced_motion else 1.35 + 0.4 * sin(Time.get_ticks_msec() * 0.004)
		elif state == "offline" or state == "unavailable":
			beacon.emission_energy_multiplier = 0.03
		else:
			beacon.emission_energy_multiplier = 0.36


func update_couriers() -> void:
	for road in roads.values():
		road["highlight"].visible = false
	for index in couriers.size():
		var courier: Dictionary = couriers[index]
		var robot: Node3D = courier["root"]
		robot.visible = index < carrier_state.size()
		if not robot.visible:
			continue
		var task: Dictionary = carrier_state[index]
		var from: String = task.get("from", "")
		var to: String = task.get("to", "")
		if not DISTRICTS.has(from) or not DISTRICTS.has(to):
			robot.visible = false
			continue
		var progress := clampf(float(task.get("progress", 1.0)), 0.0, 1.0)
		var key := route_key(from, to)
		var reverse := false
		if not roads.has(key):
			key = route_key(to, from)
			reverse = true
		if roads.has(key):
			var road: Dictionary = roads[key]
			var curve: Curve3D = road["curve"]
			var length := curve.get_baked_length()
			var distance := length * (1.0 - progress if reverse else progress)
			robot.position = curve.sample_baked(distance)
			road["highlight"].visible = true
			var heading := curve.sample_baked(minf(distance + 0.2, length)) - curve.sample_baked(maxf(distance - 0.2, 0.0))
			if reverse:
				heading = -heading
			robot.rotation.y = atan2(-heading.x, -heading.z)
		else:
			robot.position = address(to)
		var walking: bool = task.get("moving", false) and progress < 1.0 and not reduced_motion
		var stride := sin(Time.get_ticks_msec() * 0.016) * 0.45 if walking else 0.0
		courier["legs"][0].rotation.x = stride
		courier["legs"][1].rotation.x = -stride
		courier["body"].position.y = absf(stride) * 0.15


func project(point: Vector3) -> Dictionary:
	var screen := camera.unproject_position(point)
	var viewport_size := get_viewport().get_visible_rect().size
	var x := screen.x / maxf(viewport_size.x, 1.0)
	var y := screen.y / maxf(viewport_size.y, 1.0)
	return {"x": x, "y": y, "visible": not camera.is_position_behind(point) and x > -0.04 and x < 1.04 and y > -0.04 and y < 1.04}


func emit_message(message: Dictionary) -> void:
	if bridge != null:
		bridge.emit(JSON.stringify(message))


func _process(delta: float) -> void:
	read_state()
	var blend := 1.0 if reduced_motion else 1.0 - exp(-delta * 7.0)
	camera.position = camera.position.lerp(camera_target, blend)
	camera_focus = camera_focus.lerp(focus, blend)
	if camera.position.distance_squared_to(camera_focus) > 0.01:
		camera.look_at(camera_focus, Vector3.UP)
	update_workers()
	update_couriers()
	frame_accumulator += delta
	if frame_accumulator < 0.035:
		return
	frame_accumulator = 0.0
	var markers: Dictionary = {}
	for id in DISTRICTS:
		markers[id] = project(address(id) + Vector3(0, 0.8, 0.55))
	var carriers: Array = []
	for courier in couriers:
		var robot: Node3D = courier["root"]
		carriers.append(project(robot.global_position + Vector3(0, 1.9, 0)) if robot.visible else {"visible": false})
	emit_message({"kind": "positions", "markers": markers, "couriers": carriers})
	if not ready_sent:
		ready_sent = true
		emit_message({"kind": "ready"})
