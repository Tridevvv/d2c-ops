extends SceneTree

func _initialize() -> void:
	var arguments := OS.get_cmdline_user_args()
	if arguments.size() != 1:
		printerr("Provide an output path for the Godot license notices.")
		quit(1)
		return
	var output := FileAccess.open(arguments[0], FileAccess.WRITE)
	if output == null:
		printerr("Could not write the Godot license notices.")
		quit(1)
		return
	output.store_string("Godot Engine — engine and bundled third-party notices\n\n")
	output.store_string(Engine.get_license_text())
	output.store_string("\n\nThird-party licenses\n")
	for license_name in Engine.get_license_info():
		output.store_string("\n" + license_name + "\n" + Engine.get_license_info()[license_name] + "\n")
	output.store_string("\n\nThird-party copyright notices\n")
	output.store_string(JSON.stringify(Engine.get_copyright_info(), "  "))
	output.close()
	quit()
