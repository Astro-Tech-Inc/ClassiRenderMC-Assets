"""Example mod: a glowing Neon Block, a /neon command, and a build counter.

Copy this folder to start your own mod. The full API is in mods/README.txt.
"""


def setup(api):
    api.register_block("neon", "Neon Block", texture="#3cf0ff", light=12)

    def neon(args):
        try:
            slot = int(args[0]) if args else 9
        except ValueError:
            raise api.CommandError("Usage: /neon [slot 1-9]")

        api.set_hotbar_slot(slot, "neon")
        api.message(f"Neon Block is in hotbar slot {slot}")

    api.add_command("neon", neon, "/neon [slot]", "Put the Neon Block in your hotbar")

    placed = {"count": 0}

    def on_place(x, y, z, block):
        placed["count"] += 1

        if placed["count"] % 100 == 0:
            api.show_message(f"{placed['count']} blocks placed this session!")

    api.on("block_placed", on_place)
