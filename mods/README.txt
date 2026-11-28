ClassiRenderMC mods
===================

Put mods in this folder, then restart the game. Turn them on and off in
Settings > Mods. A mod is either:

  mods/<name>/mod.py      (a folder; can also hold mod.json and textures)
  mods/<name>.py          (a single file)

WARNING: mods are Python code with full access to your computer.
Only install mods from people you trust.

mod.json (optional):
  {"name": "My Mod", "version": "1.0", "author": "you", "description": "What it does"}

mod.py must define setup(api), which runs once when the game starts:

  def setup(api):
      api.register_block("neon", "Neon Block", texture="#3cf0ff", light=12)
      api.add_command("hello", lambda args: api.message("Hello!"), "/hello", "Say hello")

Blocks
  api.register_block(id, name, texture="#ffffff", top=None, bottom=None,
                     sound="stone", light=0, see_sky_through=False)
      texture/top/bottom: a PNG file in your mod folder ("textures/neon.png")
      or a colour ("#ff8800"). top/bottom default to the side texture.
      sound: "stone", "grass" or "wood". light: 0-14 makes it glow like a Lamp.
      Resource packs can override mod textures with textures/<id>.png.
  api.set_hotbar_slot(slot, block_id)   put a block in hotbar slot 1-9
  api.blocks()                          list of every block id

Commands, events and keys
  api.add_command(name, handler, usage, description)
      handler(args) gets the words typed after the command.
      raise api.CommandError("text") to show an error in chat.
  api.on(event, handler)
  tick
  block_placed
  block_broken
  world_loaded
  world_left
  chat
      tick(dt)                       every frame while in a world
      block_placed(x, y, z, block)   you placed a block
      block_broken(x, y, z, block)   you broke a block
      world_loaded(world_name)       you entered a world
      world_left()                   you left a world
      chat(username, message)        a chat message arrived
  api.bind_key(key, handler)     handler() when a key is pressed in a world
      (Panda3D key names like "g", "f6", "arrow_up"; the game's own keys are taken)

World
  api.in_world()
  api.get_block(x, y, z)         block id or None (z is up)
  api.set_block(x, y, z, block)  "air" removes; shared with LAN players
  api.player_position()          (x, y, z)
  api.teleport(x, y, z)

Output
  api.message(text)       chat line only you see
  api.show_message(text)  popup at the top of the screen
  api.play_sound(name)    e.g. "place", "chat", "respawn"
  api.log(text)           print to the console

api.game is the game object itself, for anything the API doesn't cover
(it can change between versions).

Errors in a mod are shown in chat and the console; the game keeps running.
LAN players need the same mods to see each other's mod blocks.
