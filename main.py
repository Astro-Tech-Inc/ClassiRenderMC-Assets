from panda3d.core import (
    WindowProperties,
    Vec3,
    CardMaker,
    Texture,
    TextNode,
    Filename,
    TransparencyAttrib,
    loadPrcFileData,
    Shader,
    Vec2,
    ModifierButtons,
    PNMImage,
    Fog,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    RenderState,
    TextureAttrib
)
from direct.showbase.ShowBase import ShowBase
from direct.gui.OnscreenText import OnscreenText
from direct.gui.OnscreenImage import OnscreenImage
from direct.gui.DirectGui import (
    DirectFrame,
    DirectButton,
    DirectLabel,
    DirectEntry,
    DirectSlider,
    DirectScrolledFrame
)
from direct.gui import DirectGuiGlobals as DGG
from direct.task import Task
from network import (
    DEFAULT_PORT,
    DISCOVERY_MAGIC,
    DISCOVERY_PORT,
    PROTOCOL_VERSION,
    UPnP,
    accept_connection,
    get_local_ip,
    is_web_address,
    open_connection
)
import argparse
import importlib.util
import ipaddress
import json
import math
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import wave
import zipfile
from collections import deque

loadPrcFileData("", "window-title ClassiRenderMC")
loadPrcFileData("", "sync-video false")
loadPrcFileData("", "show-frame-rate-meter false")
loadPrcFileData("", "threading-model Cull/Draw")
loadPrcFileData("", "support-threads 1")

BLOCK_AIR = "air"
BLOCK_GRASS = "grass"
BLOCK_STONE = "stone"
BLOCK_WOOD = "wood"
BLOCK_LEAVES = "leaves"

BLOCK_DIRT = "dirt"

# Chunks: the world is streamed in 16x16 columns around the player.
CHUNK_SIZE = 16
WORLD_BORDER_CHUNKS = 30_000_000
WORLD_BORDER = WORLD_BORDER_CHUNKS * CHUNK_SIZE // 2
CHUNK_LOAD_BUDGET = 0.008
WORLD_FORMAT = 2

# Superflat: grass on top, then this many layers of dirt, then stone.
FLAT_DIRT_DEPTH = 2

# Each face: direction and its corners, counter-clockwise seen from outside.
FACE_MESH = [
    ((1, 0, 0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    ((-1, 0, 0), ((0, 1, 0), (0, 0, 0), (0, 0, 1), (0, 1, 1))),
    ((0, 1, 0), ((1, 1, 0), (0, 1, 0), (0, 1, 1), (1, 1, 1))),
    ((0, -1, 0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    ((0, 0, 1), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
    ((0, 0, -1), ((1, 0, 0), (0, 0, 0), (0, 1, 0), (1, 1, 0)))
]
FACE_UVS = ((0, 0), (1, 0), (1, 1), (0, 1))

# Lighting. Faces with a block somewhere above them are in shadow; lamps add warm
# light that spreads through air, one level weaker per block.
LIGHT_MAX = 14
SHADOW_BRIGHTNESS = 0.35
LAMP_GLOW = 0.9
LAMP_TINT = (1.0, 0.82, 0.55)
LIGHT_DIRECTIONS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
# Simple fake lighting: tops brightest, bottoms darkest.
FACE_SHADE = {
    (1, 0, 0): 0.72, (-1, 0, 0): 0.72,
    (0, 1, 0): 0.86, (0, -1, 0): 0.86,
    (0, 0, 1): 1.0, (0, 0, -1): 0.55
}


# Texture name -> default file in resources/. Packs override these with textures/<name>.png.
TEXTURE_FILES = {
    "stone": "cobblestone.png",
    "grass_side": "grass.png",
    "grass_top": "grass_top.png",
    "wood": "wood.png",
    "leaves": "leaves.png"
}
RESOURCES_DIR = "resources"
LOGO_FILE = os.path.join("resources", "logo.png")
ICON_FILE = os.path.join("resources", "icon.png")
# The logo banner's width / height, and how tall it is on the title screen.
LOGO_ASPECT = 1536 / 1024
LOGO_HEIGHT = 0.64
RESOURCE_PACKS_DIR = "resourcepacks"
MODS_DIR = "mods"
# Events mods can listen to with api.on(event, handler).
MOD_EVENTS = ("tick", "block_placed", "block_broken", "world_loaded", "world_left", "chat")
# Keys the game already uses; mods can't rebind these.
RESERVED_KEYS = {"w", "a", "s", "d", "space", "shift", "mouse1", "mouse2", "mouse3", "wheel_up",
                 "wheel_down", "escape", "f1", "f3", "t", "/", *"123456789"}
PACK_CACHE_DIR = os.path.join(RESOURCE_PACKS_DIR, ".extracted")

HOTBAR_SIZE = 9
HOTBAR_SLOT = 0.13
HOTBAR_NAME_SECONDS = 2.0
# ----------------------------------------------------------------------
# Blocks and generated textures
# ----------------------------------------------------------------------

def rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def shade(color, factor):
    return tuple(max(0.0, min(1.0, v * factor)) for v in color)


class Painter:
    """Draws a 16x16 block texture. Random detail is seeded by the texture name,
    so every texture comes out the same each launch."""

    def __init__(self, name):
        self.img = PNMImage(16, 16, 3)
        self.rng = random.Random(name)

    def set(self, x, y, color, var=0.0):
        factor = 1 + self.rng.uniform(-var, var) if var else 1
        self.img.setXel(x % 16, y % 16, *shade(color, factor))

    def fill(self, color, var=0.08):
        for x in range(16):
            for y in range(16):
                self.set(x, y, color, var)

    def speckle(self, color, chance, var=0.08):
        for x in range(16):
            for y in range(16):
                if self.rng.random() < chance:
                    self.set(x, y, color, var)

    def border(self, color):
        for i in range(16):
            for x, y in ((i, 0), (i, 15), (0, i), (15, i)):
                self.set(x, y, color, 0.03)

    def bricks(self, brick, mortar, width=8, height=4, var=0.08):
        for y in range(16):
            offset = (width // 2) * ((y // height) % 2)

            for x in range(16):
                is_mortar = y % height == height - 1 or (x + offset) % width == width - 1
                self.set(x, y, mortar if is_mortar else brick, var)


def paint_noise(color, var=0.1):
    return lambda p: p.fill(rgb(color), var)


def paint_speckled(color, dot, chance=0.25):
    return lambda p: (p.fill(rgb(color)), p.speckle(rgb(dot), chance))


def paint_bricks(color, mortar, width=8, height=4):
    return lambda p: p.bricks(rgb(color), rgb(mortar), width, height)


def paint_lamp(p):
    p.fill(rgb("#ffe08a"), 0.05)
    p.border(rgb("#6b4e2a"))

    for i in range(16):
        p.set(i, 8, rgb("#c9963e"))
        p.set(8, i, rgb("#c9963e"))


# Block id -> {"name", "side", "top", "bottom", "sound"}; texture keys point into
# TEXTURE_FILES (images in resources/) or GENERATED_TEXTURES (painted at startup).
BLOCK_DEFS = {}
GENERATED_TEXTURES = {}
MOD_TEXTURE_FILES = {}


def add_block(block_id, name, sound="stone", side=None, top=None, bottom=None):
    side = side or block_id
    BLOCK_DEFS[block_id] = {
        "name": name,
        "side": side,
        "top": top or side,
        "bottom": bottom or top or side,
        "sound": sound
    }


def add_painted_block(block_id, name, painter, sound="stone"):
    GENERATED_TEXTURES[block_id] = painter
    add_block(block_id, name, sound)


# The nine building blocks, in hotbar order.
add_block(BLOCK_GRASS, "Grass Block", "grass", side="grass_side", top="grass_top", bottom=BLOCK_DIRT)
add_painted_block(BLOCK_DIRT, "Dirt", paint_speckled("#8a6142", "#6f4c33", 0.2), "grass")
add_block(BLOCK_STONE, "Cobblestone", "stone", side="stone")
add_block(BLOCK_WOOD, "Wood", "wood", side="wood")
add_block(BLOCK_LEAVES, "Leaves", "grass", side="leaves")
add_painted_block("stone_bricks", "Stone Bricks", paint_bricks("#7a7a7a", "#5a5a5a", 8, 8))
add_painted_block("bricks", "Bricks", paint_bricks("#96503f", "#b8aca0"))
add_painted_block("white_concrete", "White Concrete", paint_noise("#dcdfe0", 0.02))
add_painted_block("lamp", "Lamp", paint_lamp)
BLOCK_DEFS["lamp"]["light"] = LIGHT_MAX

HOTBAR_BLOCKS = list(BLOCK_DEFS)
BLOCK_NAMES = {block_id: info["name"] for block_id, info in BLOCK_DEFS.items()}
# Blocks that give off light, and blocks that let sky light through (leaves).
LIGHT_LEVELS = {block_id: info["light"] for block_id, info in BLOCK_DEFS.items() if info.get("light")}
SKY_THROUGH = {BLOCK_LEAVES}


def paint_texture(key):
    painter = Painter(key)
    GENERATED_TEXTURES[key](painter)
    return painter.img


# Extra names accepted by /setblock and /fill.
BLOCK_ALIASES = {
    "cobblestone": BLOCK_STONE,
    "cobble": BLOCK_STONE,
    "log": BLOCK_WOOD,
    "leaf": BLOCK_LEAVES
}
FILL_LIMIT = 8192


MODS_README = """ClassiRenderMC mods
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
{events}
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
"""

SETTINGS_FILE = "settings.json"

WORLDS_DIR = "worlds"
WORLD_META_FILE = "level.json"
WORLD_BLOCKS_FILE = "blocks.json"
DEFAULT_WORLD_NAME = "New World"
WORLDS_PER_PAGE = 4
AUTOSAVE_SECONDS = 60
SPAWN_POS = (0.0, -8.0, 3.0)
SKY_COLOR = (0.45, 0.75, 1.0, 1)

# Chunk shader: vertex colour RGB is sky light (shadows), alpha is lamp light.
# Alpha 1 marks light-emitting blocks: always full bright.
CHUNK_VERTEX_SHADER = """
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 uv;
varying vec4 light;
varying float viewDistance;

void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    uv = p3d_MultiTexCoord0;
    light = p3d_Color;
    viewDistance = length((p3d_ModelViewMatrix * p3d_Vertex).xyz);
}
"""

CHUNK_FRAGMENT_SHADER = """
#version 120
uniform sampler2D p3d_Texture0;
uniform vec3 daylight;
uniform vec3 lampTint;
uniform vec3 fogColor;
uniform vec2 fogRange;
varying vec2 uv;
varying vec4 light;
varying float viewDistance;

void main() {
    vec3 lit = light.a > 0.99 ? vec3(1.0) : min(light.rgb * daylight + light.a * lampTint, vec3(1.0));
    vec3 color = texture2D(p3d_Texture0, uv).rgb * lit;
    float fog = clamp((viewDistance - fogRange.x) / (fogRange.y - fogRange.x), 0.0, 1.0);
    gl_FragColor = vec4(mix(color, fogColor, fog), 1.0);
}
"""

# Falling this many blocks below the bottom of the world sends you back to spawn.
VOID_DEPTH = 24

# Sound effects are written as MIDI notes and synthesised to .wav files at startup,
# because Panda3D's default (OpenAL) audio can't play .mid files directly.
# Each note is (midi_note, start_seconds, length_seconds, velocity 0-127).
# "wave" is the instrument (square, triangle or sine), "noise" mixes in white noise
# (0-1) for crunchy sounds, and "slide" bends each note by that many semitones.
SFX_DIR = "sfx_cache"
SFX_SAMPLE_RATE = 22050
SFX_DEFS = {
    "break_stone": {"wave": "square", "noise": 0.75, "slide": -5,
                    "notes": [(45, 0.00, 0.10, 115), (38, 0.03, 0.14, 90)]},
    "break_grass": {"wave": "triangle", "noise": 0.85, "slide": -3,
                    "notes": [(57, 0.00, 0.09, 95), (52, 0.03, 0.11, 70)]},
    "break_wood": {"wave": "square", "noise": 0.35, "slide": -7,
                   "notes": [(52, 0.00, 0.08, 110), (47, 0.04, 0.12, 85)]},
    "place": {"wave": "triangle", "noise": 0.4, "slide": -2,
              "notes": [(60, 0.00, 0.07, 110)]},
    "step_stone": {"wave": "square", "noise": 0.8, "slide": 0,
                   "notes": [(43, 0.00, 0.05, 60)]},
    "step_grass": {"wave": "triangle", "noise": 0.9, "slide": 0,
                   "notes": [(55, 0.00, 0.06, 55)]},
    "step_wood": {"wave": "triangle", "noise": 0.5, "slide": 0,
                  "notes": [(50, 0.00, 0.05, 65)]},
    "land": {"wave": "triangle", "noise": 0.7, "slide": -4,
             "notes": [(40, 0.00, 0.12, 110)]},
    "respawn": {"wave": "square", "noise": 0.0, "slide": 0,
                "notes": [(60, 0.00, 0.09, 90), (64, 0.08, 0.09, 90),
                          (67, 0.16, 0.09, 90), (72, 0.24, 0.22, 100)]},
    "chat": {"wave": "triangle", "noise": 0.0, "slide": 0,
             "notes": [(79, 0.00, 0.06, 80), (84, 0.06, 0.10, 80)]}
}
STEP_DISTANCE = 1.7
HARD_LANDING_SPEED = 11.0

# Flying: double-tap Space to toggle; Space rises, Shift sinks.
DOUBLE_TAP_SECONDS = 0.3
FLY_SPEED_MULTIPLIER = 2.0
FLY_VERTICAL_SPEED = 8.0
REMOTE_SFX_RANGE = 24.0

FACE_DEFS = [
    ((0, 1, 0), 0, 0, 0),
    ((0, -1, 0), 180, 0, 0),
    ((1, 0, 0), 90, 0, 0),
    ((-1, 0, 0), -90, 0, 0),
    ((0, 0, 1), 0, -90, 0),
    ((0, 0, -1), 0, 90, 0)
]

DEFAULT_SETTINGS = {
    "fov": 75,
    "uiScale": 1.0,
    "mouseSensitivity": 0.14,
    "playerSpeed": 6.0,
    "jumpPower": 8.5,
    "gravityStrength": 22.0,
    "maxRayDistance": 7.0,
    "chatVisibleSeconds": 10,
    "soundVolume": 1.0,
    "renderDistance": 4,
    "showFps": False,
    "disabledMods": [],
    "hostPort": 40405,
    "hostUpnp": True,
    "lastServerAddress": "",
    "resourcePacks": []
}

SETTING_RANGES = {
    "fov": (60, 110),
    "uiScale": (0.75, 1.6),
    "mouseSensitivity": (0.03, 0.5),
    "playerSpeed": (1, 20),
    "jumpPower": (1, 20),
    "gravityStrength": (1, 40),
    "maxRayDistance": (2, 20),
    "chatVisibleSeconds": (1, 30),
    "soundVolume": (0, 1),
    "renderDistance": (2, 12)
}

OPTION_LABELS = {
    "fov": "Field of View",
    "uiScale": "UI Scale",
    "mouseSensitivity": "Mouse Sensitivity",
    "playerSpeed": "Walk Speed",
    "jumpPower": "Jump Power",
    "gravityStrength": "Gravity",
    "maxRayDistance": "Reach Distance",
    "chatVisibleSeconds": "Chat Fade Time",
    "soundVolume": "Sound Volume",
    "renderDistance": "Render Distance",
    "showFps": "Show FPS"
}

SETTINGS_TABS = [
    ("Video", ["renderDistance", "fov", "uiScale", "showFps"]),
    ("Controls", ["mouseSensitivity"]),
    ("Audio", ["soundVolume"]),
    ("Gameplay", ["playerSpeed", "jumpPower", "gravityStrength", "maxRayDistance", "chatVisibleSeconds"]),
    ("Mods", "mods"),
    ("Resource Packs", "packs")
]

SETTING_DESCRIPTIONS = {
    "renderDistance": "How many chunks you can see",

    "fov": "How wide the camera sees",
    "uiScale": "Size of menus and the HUD",
    "showFps": "Frame counter in the corner (F3)",
    "mouseSensitivity": "How fast the camera turns",
    "soundVolume": "Volume of all sound effects",
    "playerSpeed": "How fast you walk",
    "jumpPower": "How high you jump",
    "gravityStrength": "How fast you fall",
    "maxRayDistance": "How far away you can reach",
    "chatVisibleSeconds": "How long chat stays visible"
}

CONTROLS_HELP = [
    ("W A S D", "Move"),
    ("Space", "Jump"),
    ("Space x2", "Fly on/off"),
    ("Shift", "Fly down"),
    ("Left Click", "Break block"),
    ("Right Click", "Place block"),
    ("Middle Click", "Pick block"),
    ("1-9 / Scroll", "Hotbar slot"),
    ("T", "Chat"),
    ("/", "Command"),
    ("F1", "Screenshot"),
    ("F3", "Show FPS"),
    ("Esc", "Menu")
]

# UI style. Button colours are (normal, pressed, hover, disabled).
UI_TEXT = (1, 1, 1, 1)
UI_TEXT_MUTED = (0.72, 0.76, 0.82, 1)
UI_TEXT_DISABLED = (0.45, 0.47, 0.50, 1)
UI_ACCENT = (0.45, 0.75, 1.0, 1)
UI_SHADOW = (0, 0, 0, 0.75)
UI_BACKDROP = (0, 0, 0, 0.45)
UI_TITLE_BACKDROP = (0, 0, 0, 0.25)
UI_PANEL = (0.07, 0.08, 0.10, 0.97)
UI_HUD_BG = (0, 0, 0, 0.45)
UI_TEXT_SCALE = 0.05
UI_BUTTON = (
    (0.18, 0.20, 0.24, 1),
    (0.12, 0.13, 0.16, 1),
    (0.28, 0.34, 0.44, 1),
    (0.11, 0.12, 0.14, 1)
)
UI_BUTTON_ON = (
    (0.20, 0.45, 0.30, 1),
    (0.14, 0.32, 0.22, 1),
    (0.26, 0.56, 0.38, 1),
    (0.11, 0.12, 0.14, 1)
)
UI_BUTTON_DANGER = (
    (0.18, 0.20, 0.24, 1),
    (0.35, 0.12, 0.12, 1),
    (0.55, 0.20, 0.20, 1),
    (0.11, 0.12, 0.14, 1)
)
UI_BUTTON_DANGER_SOLID = (
    (0.45, 0.15, 0.15, 1),
    (0.35, 0.10, 0.10, 1),
    (0.60, 0.20, 0.20, 1),
    (0.11, 0.12, 0.14, 1)
)
UI_SLIDER_THUMB = (
    (0.45, 0.75, 1.0, 1),
    (0.35, 0.60, 0.85, 1),
    (0.65, 0.85, 1.0, 1),
    (0.40, 0.40, 0.40, 1)
)


def format_setting_value(key, value):
    if isinstance(value, bool):
        return "ON" if value else "OFF"

    if key == "uiScale":
        return f"{float(value):.2f}x"

    if key == "chatVisibleSeconds":
        return f"{float(value):.0f}s"

    if key == "soundVolume":
        return f"{float(value) * 100:.0f}%"

    if key == "renderDistance":
        return f"{int(value)} chunks"

    if isinstance(value, int):
        return str(value)

    if abs(float(value)) < 1:
        return f"{float(value):.3f}"

    return f"{float(value):.2f}"


def generate_chunk(cx, cy, top_z, bottom_z):
    """Superflat chunk: grass on top, then dirt, then stone."""
    blocks = {}
    chunk_x, chunk_y = cx * CHUNK_SIZE, cy * CHUNK_SIZE

    for x in range(chunk_x, chunk_x + CHUNK_SIZE):
        for y in range(chunk_y, chunk_y + CHUNK_SIZE):
            for z in range(bottom_z, top_z + 1):
                if z == top_z:
                    blocks[(x, y, z)] = BLOCK_GRASS
                elif z >= top_z - FLAT_DIRT_DEPTH:
                    blocks[(x, y, z)] = BLOCK_DIRT
                else:
                    blocks[(x, y, z)] = BLOCK_STONE

    return blocks


def midi_to_freq(note):
    return 440.0 * 2 ** ((note - 69) / 12)


def synth_sfx(definition, sample_rate=SFX_SAMPLE_RATE):
    """Render a list of MIDI notes to samples in the range -1..1."""
    notes = definition["notes"]
    waveform = definition.get("wave", "square")
    noise_mix = definition.get("noise", 0.0)
    slide = definition.get("slide", 0)

    length = max(start + duration for _, start, duration, _ in notes) + 0.02
    samples = [0.0] * int(length * sample_rate)

    # Fixed seed so the noise, and so the sound, is the same every launch.
    rng = random.Random(1)
    attack = 0.004 * sample_rate

    for note, start, duration, velocity in notes:
        first = int(start * sample_rate)
        count = max(1, int(duration * sample_rate))
        amp = velocity / 127
        phase = 0.0

        for i in range(count):
            t = i / count
            phase = (phase + midi_to_freq(note + slide * t) / sample_rate) % 1.0

            if waveform == "square":
                tone = 1.0 if phase < 0.5 else -1.0
            elif waveform == "triangle":
                tone = 4 * abs(phase - 0.5) - 1
            else:
                tone = math.sin(phase * math.tau)

            value = tone * (1 - noise_mix) + rng.uniform(-1, 1) * noise_mix
            envelope = min(1.0, i / attack) * (1 - t) ** 2
            index = first + i

            if index < len(samples):
                samples[index] += value * amp * envelope

    peak = max(1.0, max(abs(sample) for sample in samples))
    return [sample / peak for sample in samples]


def write_wav(path, samples, sample_rate=SFX_SAMPLE_RATE):
    frames = struct.pack(f"<{len(samples)}h", *(int(sample * 0.6 * 32767) for sample in samples))

    with wave.open(path, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(sample_rate)
        file.writeframes(frames)


def nice_setting_name(key):
    result = ""

    for i, char in enumerate(key):
        if i > 0 and char.isupper():
            result += " "

        result += char

    return result.replace("_", " ").title()


class WorldStore:
    """Saved worlds live in worlds/<folder>/ as level.json (metadata) + blocks.json."""

    @staticmethod
    def path(folder, filename=""):
        return os.path.join(WORLDS_DIR, folder, filename)

    @staticmethod
    def write_json(path, data):
        # Write to a temp file first so a crash mid-save can't corrupt the world.
        temp_path = path + ".tmp"

        with open(temp_path, "w", encoding="utf-8") as file:
            json.dump(data, file)

        os.replace(temp_path, path)

    @staticmethod
    def list_worlds():
        worlds = []

        if not os.path.isdir(WORLDS_DIR):
            return worlds

        for folder in os.listdir(WORLDS_DIR):
            try:
                with open(WorldStore.path(folder, WORLD_META_FILE), "r", encoding="utf-8") as file:
                    meta = json.load(file)
            except (OSError, ValueError):
                continue

            if not isinstance(meta, dict):
                continue

            worlds.append({
                "folder": folder,
                "name": str(meta.get("name") or folder),
                "lastPlayed": float(meta.get("lastPlayed") or 0)
            })

        worlds.sort(key=lambda world: world["lastPlayed"], reverse=True)
        return worlds

    @staticmethod
    def make_folder(name):
        base = "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_") or "World"
        folder = base
        number = 2

        while os.path.exists(WorldStore.path(folder)):
            folder = f"{base}_{number}"
            number += 1

        os.makedirs(WorldStore.path(folder))
        return folder

    @staticmethod
    def load(folder):
        with open(WorldStore.path(folder, WORLD_META_FILE), "r", encoding="utf-8") as file:
            meta = json.load(file)

        with open(WorldStore.path(folder, WORLD_BLOCKS_FILE), "r", encoding="utf-8") as file:
            raw_blocks = json.load(file)

        blocks = {(int(x), int(y), int(z)): str(block) for x, y, z, block in raw_blocks}
        return meta, blocks

    @staticmethod
    def save(folder, meta, blocks):
        os.makedirs(WorldStore.path(folder), exist_ok=True)
        WorldStore.write_json(
            WorldStore.path(folder, WORLD_BLOCKS_FILE),
            [[x, y, z, block] for (x, y, z), block in blocks.items()]
        )
        WorldStore.write_json(WorldStore.path(folder, WORLD_META_FILE), meta)

    @staticmethod
    def delete(folder):
        path = os.path.abspath(WorldStore.path(folder))

        # Only ever delete a direct child of the worlds folder.
        if os.path.dirname(path) != os.path.abspath(WORLDS_DIR):
            raise ValueError("invalid world folder")

        shutil.rmtree(path)


JOIN_TIMEOUT = 15.0


class LanManager:
    """Multiplayer. The host runs a TCP server and relays everything; players connect to it.
    Works on a home network (found automatically over UDP broadcast) and over the internet
    (with the port forwarded on the host's router, by hand or automatically via UPnP)."""

    DISCOVERY_PORT = DISCOVERY_PORT
    GAME_PORT = DEFAULT_PORT
    DISCOVERY_MAGIC = DISCOVERY_MAGIC

    def __init__(self, game):
        self.game = game
        self.running = False
        self.hosting = False
        self.client = False
        self.host_ip = ""
        self.game_port = self.GAME_PORT
        self.password = ""
        self.available_worlds = {}
        self.last_broadcast = 0
        self.last_position_send = 0
        self.server_addr = None
        self.server_socket = None
        self.connection = None
        self.connect_started = 0.0
        self.discovery_socket = None
        # Host: Connection -> username of everyone who has joined.
        self.peers = {}
        self.inbox = deque()
        self.upnp = None
        self.upnp_status = ""
        self.public_ip = ""
        self.discovery_listener_running = True
        threading.Thread(target=self.discovery_listener, daemon=True).start()

    def get_local_ip(self):
        return self.game.get_local_ip()

    def make_socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except Exception:
            pass

        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        return sock

    def get_broadcast_targets(self):
        local_ip = self.get_local_ip()
        targets = [("255.255.255.255", self.DISCOVERY_PORT)]
        parts = local_ip.split(".")

        if len(parts) == 4:
            targets.append((f"{parts[0]}.{parts[1]}.{parts[2]}.255", self.DISCOVERY_PORT))

        return targets

    # Hosting -----------------------------------------------------------------

    def start_host(self, port=None, password="", use_upnp=True):
        self.stop()
        port = int(port or self.GAME_PORT)

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            server.bind(("0.0.0.0", port))
            server.listen(16)
        except OSError:
            server.close()
            raise

        server.settimeout(0.5)
        self.server_socket = server
        self.running = True
        self.hosting = True
        self.host_ip = self.get_local_ip()
        self.game_port = port
        self.password = password
        self.public_ip = ""
        threading.Thread(target=self.accept_loop, args=(server,), daemon=True).start()

        self.game.system_message(f"Hosting on port {port}. Home-network players: {self.host_ip}:{port}")

        if use_upnp:
            self.upnp_status = "Setting up port forwarding..."
            threading.Thread(target=self.setup_upnp, args=(port,), daemon=True).start()
        else:
            self.upnp_status = f"For internet players, forward TCP port {port} to {self.host_ip} on your router."
            self.game.system_message(self.upnp_status)

    def accept_loop(self, server):
        while self.hosting and server is self.server_socket:
            try:
                sock, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            # Plain TCP or WebSocket (Cloudflare Tunnel); the player is added to peers
            # once their join packet checks out.
            threading.Thread(target=accept_connection, args=(sock, self.inbox), daemon=True).start()

    def setup_upnp(self, port):
        upnp = UPnP()

        try:
            if not upnp.discover():
                raise RuntimeError("no UPnP router found")

            upnp.add_mapping(port, self.host_ip)

            if not (self.hosting and self.game_port == port):
                upnp.remove_mapping(port)
                return

            self.upnp = upnp
            ip = upnp.external_ip()
            self.public_ip = ip

            try:
                public = ipaddress.ip_address(ip).is_global
            except ValueError:
                public = False

            if public:
                status = f"Port forwarded. Internet players can join at {ip}:{port}"
            else:
                status = (f"Port forwarded, but your router's address ({ip or 'unknown'}) isn't public. "
                          "Your internet provider may not allow hosting (CGNAT).")
        except Exception as e:
            status = (f"Automatic port forwarding failed ({e}). For internet players, forward "
                      f"TCP port {port} to {self.host_ip} on your router.")

        if self.hosting and self.game_port == port:
            self.upnp_status = status
            self.inbox.append((None, {"type": "_status", "message": status}))

    # Joining -------------------------------------------------------------------

    def start_client(self, address, port, password=""):
        """port is ignored for web addresses (Cloudflare tunnels, ws:// URLs)."""
        self.stop()
        self.running = True
        self.client = True
        self.server_addr = (address, int(port or 0))
        self.password = password
        self.connect_started = time.time()
        threading.Thread(target=self.connect, args=self.server_addr + (password,), daemon=True).start()
        self.game.show_message(f"Connecting to {self.game.format_address(address, port)}...")

    def connect(self, address, port, password):
        try:
            connection = open_connection(address, port, self.inbox)
        except (OSError, ValueError) as e:
            where = self.game.format_address(address, port)
            self.inbox.append((None, {"type": "_failed", "message": f"Couldn't connect to {where}: {e}"}))
            return

        if not (self.client and self.server_addr == (address, port)):
            connection.close()
            return

        self.connection = connection
        self.connection.send({"type": "join", "username": self.game.username,
                              "version": PROTOCOL_VERSION, "password": password})

    def stop(self, wait=False):
        for conn in list(self.peers):
            conn.send({"type": "kick", "message": "The host stopped the game"})
            conn.close()

        if self.connection:
            self.connection.close()

        if self.server_socket:
            try:
                self.server_socket.close()
            except OSError:
                pass

        if self.upnp:
            upnp, port = self.upnp, self.game_port

            def remove():
                try:
                    upnp.remove_mapping(port)
                except Exception:
                    pass

            if wait:
                remove()
            else:
                threading.Thread(target=remove, daemon=True).start()

        self.running = False
        self.hosting = False
        self.client = False
        self.server_addr = None
        self.server_socket = None
        self.connection = None
        self.peers = {}
        self.upnp = None
        self.upnp_status = ""
        self.public_ip = ""
        self.inbox.clear()

    # Home-network discovery (UDP broadcast) --------------------------------------

    def scan_worlds(self):
        self.available_worlds = {}
        scan_socket = None

        try:
            scan_socket = self.make_socket()
            scan_socket.bind(("0.0.0.0", 0))
            data = json.dumps({"magic": self.DISCOVERY_MAGIC, "type": "scan",
                               "username": self.game.username}).encode("utf-8")

            for target in self.get_broadcast_targets():
                try:
                    scan_socket.sendto(data, target)
                except Exception:
                    pass

            start = time.time()

            while time.time() - start < 1.5:
                try:
                    data, addr = scan_socket.recvfrom(4096)
                    self.remember_announce(json.loads(data.decode("utf-8")), addr)
                except socket.timeout:
                    pass
                except Exception:
                    pass
        except Exception as e:
            print("LAN scan error:", e)

        if scan_socket:
            try:
                scan_socket.close()
            except Exception:
                pass

    def remember_announce(self, msg, addr):
        if msg.get("magic") != self.DISCOVERY_MAGIC or msg.get("type") != "announce":
            return

        ip = msg.get("ip", addr[0])
        port = int(msg.get("port", self.GAME_PORT))
        self.available_worlds[f"{ip}:{port}"] = {
            "world_name": msg.get("world_name", "ClassiRenderMC World"),
            "host_username": msg.get("host_username", "Player"),
            "ip": ip,
            "port": port,
            "password": bool(msg.get("password", False))
        }

    def discovery_listener(self):
        try:
            self.discovery_socket = self.make_socket()
            self.discovery_socket.bind(("0.0.0.0", self.DISCOVERY_PORT))
            print(f"LAN discovery listening on UDP {self.DISCOVERY_PORT}")
        except Exception as e:
            print("LAN discovery failed:", e)
            return

        while self.discovery_listener_running:
            try:
                data, addr = self.discovery_socket.recvfrom(4096)
                msg = json.loads(data.decode("utf-8"))

                if msg.get("magic") != self.DISCOVERY_MAGIC:
                    continue

                if msg.get("type") == "scan" and self.hosting:
                    self.send_discovery_announce(addr)

                self.remember_announce(msg, addr)
            except socket.timeout:
                pass
            except Exception:
                pass

    def send_discovery_announce(self, addr=None):
        if not self.hosting or not self.discovery_socket:
            return

        data = json.dumps({
            "magic": self.DISCOVERY_MAGIC,
            "type": "announce",
            "world_name": self.game.get_world_display_name(),
            "host_username": self.game.username,
            "ip": self.get_local_ip(),
            "port": self.game_port,
            "password": bool(self.password)
        }).encode("utf-8")

        try:
            for target in ([addr] if addr else self.get_broadcast_targets()):
                self.discovery_socket.sendto(data, target)
        except Exception:
            pass

    # Sending ---------------------------------------------------------------------

    def send_packet(self, conn, packet):
        if conn:
            conn.send(packet)

    def broadcast_packet(self, packet, exclude=None):
        if self.hosting:
            for conn in list(self.peers):
                if conn is not exclude:
                    conn.send(packet)
        elif self.client and self.connection:
            self.connection.send(packet)

    def find_peer_by_username(self, username):
        wanted = username.lower()

        for conn, peer_username in self.peers.items():
            if peer_username.lower() == wanted:
                return conn

        return None

    def system_chat(self, message):
        return {"type": "chat", "username": "System", "message": message, "to": None, "private": False}

    def send_chat(self, message, target_username=None):
        message = message.strip()

        if not message:
            return

        if not self.running:
            self.game.add_chat_line("[System] Host or join a game first.")
            return

        packet = {"type": "chat", "username": self.game.username, "message": message, "to": target_username}

        if self.hosting:
            self.route_chat_packet(packet, None)
        elif self.connection:
            self.connection.send(packet)

    def route_chat_packet(self, packet, source):
        username = packet.get("username", "Player")
        message = str(packet.get("message", ""))[:500]
        target = packet.get("to", None)

        if target:
            private_packet = {"type": "chat", "username": username, "message": message,
                              "to": target, "private": True}

            if target.lower() == self.game.username.lower():
                self.game.receive_chat_message(username, message, private=True, target=target)
                self.send_packet(source, private_packet)
                return

            target_conn = self.find_peer_by_username(target)

            if not target_conn:
                if source:
                    source.send(self.system_chat(f"User '{target}' was not found."))
                else:
                    self.game.add_chat_line(f"[System] User '{target}' was not found.")
                return

            target_conn.send(private_packet)

            if source:
                source.send(private_packet)
            else:
                self.game.receive_chat_message(username, message, private=True, target=target)
            return

        self.game.receive_chat_message(username, message, private=False)
        self.broadcast_packet({"type": "chat", "username": username, "message": message,
                               "to": None, "private": False}, exclude=source)

    def send_position(self):
        pos = self.game.playerPos
        self.broadcast_packet({"type": "pos", "username": self.game.username, "x": pos.x, "y": pos.y, "z": pos.z})

    def send_block_update(self, x, y, z, block):
        self.broadcast_packet({"type": "setblock", "x": x, "y": y, "z": z, "block": block})

    # Receiving (always on the main thread, from tick) ----------------------------------

    def handle_join(self, conn, packet):
        username = self.game.clean_username(str(packet.get("username", "Player")))
        taken = {name.lower() for name in self.peers.values()} | {self.game.username.lower()}

        if packet.get("version") != PROTOCOL_VERSION:
            reason = "Your game version doesn't match the host's"
        elif self.password and packet.get("password") != self.password:
            reason = "Wrong password"
        elif username.lower() in taken:
            reason = f"The name {username} is already in use"
        else:
            reason = None

        if reason:
            conn.send({"type": "kick", "message": reason})
            conn.close()
            return

        self.peers[conn] = username
        conn.send({
            "type": "welcome",
            "username": self.game.username,
            "flat": self.game.flatWorld,
            "blocks": [[x, y, z, block] for (x, y, z), block in self.game.get_all_edits().items()]
        })
        self.game.show_message(f"{username} joined")
        self.game.add_chat_line(f"[System] {username} joined")
        self.broadcast_packet(self.system_chat(f"{username} joined"), exclude=conn)

    def handle_game_packet(self, packet, conn):
        packet_type = packet.get("type", "")

        if packet_type == "_status":
            self.game.system_message(packet["message"])
            return

        if packet_type == "_failed":
            if self.client:
                self.game.on_connection_lost(packet["message"])
            return

        if packet_type == "_closed":
            if self.hosting and conn in self.peers:
                username = self.peers.pop(conn)
                self.game.forget_remote_player(username)
                self.game.add_chat_line(f"[System] {username} left")
                self.broadcast_packet(self.system_chat(f"{username} left"))
            elif self.client and conn is self.connection:
                self.game.on_connection_lost("Lost connection to the host")
            return

        if self.hosting:
            if packet_type == "join" and conn not in self.peers:
                self.handle_join(conn, packet)
                return

            # Ignore anything from connections that haven't joined.
            if conn not in self.peers:
                return

            # Players can only speak and move as themselves.
            packet["username"] = self.peers[conn]
        elif conn is not self.connection:
            return

        if packet_type == "kick" and self.client:
            self.game.on_connection_lost(str(packet.get("message", "Disconnected by the host")))

        elif packet_type == "welcome" and self.client:
            new_blocks = {}

            for item in packet.get("blocks") or []:
                x, y, z, block = item
                new_blocks[(int(x), int(y), int(z))] = block

            self.game.on_lan_world_received(bool(packet.get("flat", True)), new_blocks)
            self.game.show_message(f"Joined {packet.get('username', 'the host')}'s world")

        elif packet_type == "chat":
            if self.hosting:
                self.route_chat_packet(packet, conn)
            else:
                self.game.receive_chat_message(packet.get("username", "Player"), packet.get("message", ""),
                                               private=bool(packet.get("private", False)),
                                               target=packet.get("to", None))

        elif packet_type == "pos":
            username = packet.get("username", "Player")

            if username != self.game.username:
                self.game.remote_players[username] = {
                    "pos": [float(packet.get("x", 0)), float(packet.get("y", 0)), float(packet.get("z", 0))],
                    "last_seen": time.time()
                }

            if self.hosting:
                self.broadcast_packet(packet, exclude=conn)

        elif packet_type == "setblock":
            x, y, z = int(packet.get("x")), int(packet.get("y")), int(packet.get("z"))
            block = packet.get("block")

            if block != BLOCK_AIR and block not in BLOCK_DEFS:
                block = BLOCK_STONE

            self.game.queue_block_update(x, y, z, block)

            if self.hosting:
                self.broadcast_packet(packet, exclude=conn)

    def tick(self):
        while self.inbox:
            conn, packet = self.inbox.popleft()

            try:
                self.handle_game_packet(packet, conn)
            except (KeyError, TypeError, ValueError):
                continue

        now = time.time()

        if self.client and self.game.waitingForWorld and now - self.connect_started > JOIN_TIMEOUT:
            self.game.on_connection_lost("The host didn't respond")
            return

        if self.hosting and now - self.last_broadcast > 1.0:
            self.send_discovery_announce()
            self.last_broadcast = now

        if self.running and now - self.last_position_send > 0.05:
            self.send_position()
            self.last_position_send = now


class CommandError(Exception):
    """Shown to the player as a chat message."""


class CommandUsageError(CommandError):
    """Wrong arguments: show the command's usage line."""


class ModAPI:
    """The object a mod's setup(api) function receives. Documented in mods/README.txt."""

    CommandError = CommandError

    def __init__(self, game, mod):
        self.game = game
        self.mod = mod
        self.folder = mod["folder"]

    # Blocks -------------------------------------------------------------

    def register_block(self, block_id, name, texture="#ffffff", top=None, bottom=None,
                       sound="stone", light=0, see_sky_through=False):
        """Add a block. Textures are a PNG path inside the mod folder, or a colour like "#ff8800"."""
        block_id = str(block_id).lower()

        if block_id in BLOCK_DEFS or block_id == BLOCK_AIR:
            raise ValueError(f"A block called '{block_id}' already exists")

        if sound not in ("stone", "grass", "wood"):
            raise ValueError("sound must be 'stone', 'grass' or 'wood'")

        keys = {}

        for face, source in (("side", texture), ("top", top), ("bottom", bottom)):
            if source is not None:
                keys[face] = block_id if face == "side" else f"{block_id}_{face}"
                self.game.register_mod_texture(keys[face], source, self.folder)

        add_block(block_id, name, sound, side=keys["side"], top=keys.get("top"), bottom=keys.get("bottom"))
        BLOCK_NAMES[block_id] = name

        if light:
            BLOCK_DEFS[block_id]["light"] = LIGHT_LEVELS[block_id] = max(1, min(LIGHT_MAX, int(light)))

        if see_sky_through:
            SKY_THROUGH.add(block_id)

        self.mod["blocks"].append(block_id)

    def set_hotbar_slot(self, slot, block_id):
        """Put a block in hotbar slot 1-9."""
        if not 1 <= int(slot) <= HOTBAR_SIZE:
            raise CommandError(f"Slot must be 1-{HOTBAR_SIZE}")

        if block_id not in BLOCK_DEFS:
            raise ValueError(f"Unknown block '{block_id}'")

        self.game.hotbar[int(slot) - 1] = block_id
        self.game.update_hotbar()

    def blocks(self):
        return list(BLOCK_DEFS)

    # Commands, events, keys ----------------------------------------------

    def add_command(self, name, handler, usage=None, description=""):
        """Add a chat command. handler(args) gets the words after the command name."""
        name = str(name).lower().lstrip("/")

        if name in self.game.get_commands() or name in self.game.COMMAND_ALIASES:
            raise ValueError(f"The command /{name} already exists")

        def run(args):
            try:
                handler(args)
            except CommandError:
                raise
            except Exception as e:
                self.game.report_mod_error(self.mod, e)

        self.game.modCommands[name] = (run, usage or f"/{name}", f"{description} [{self.mod['name']}]")

    def on(self, event, handler):
        """Call handler when something happens. See MOD_EVENTS for the list."""
        if event not in MOD_EVENTS:
            raise ValueError(f"Unknown event '{event}'. Events: {', '.join(MOD_EVENTS)}")

        self.game.modHandlers[event].append((self.mod, handler))

    def bind_key(self, key, handler):
        """Call handler() when a key is pressed in a world (not in menus or chat)."""
        key = str(key).lower()

        if key in RESERVED_KEYS:
            raise ValueError(f"The game already uses '{key}'")

        self.game.accept(key, self.game.run_mod_key, [self.mod, handler])

    # World -----------------------------------------------------------------

    def in_world(self):
        return self.game.inWorld

    def get_block(self, x, y, z):
        """Block id at a position, or None for air (or an unloaded chunk)."""
        return self.game.blocks.get((math.floor(x), math.floor(y), math.floor(z)))

    def set_block(self, x, y, z, block):
        """Place a block ("air" removes it). Shared with LAN players."""
        if block != BLOCK_AIR and block not in BLOCK_DEFS:
            raise ValueError(f"Unknown block '{block}'")

        x, y, z = math.floor(x), math.floor(y), math.floor(z)
        self.game.set_block(x, y, z, block)
        self.game.lan.send_block_update(x, y, z, block)

    def player_position(self):
        p = self.game.playerPos
        return p.x, p.y, p.z

    def teleport(self, x, y, z):
        self.game.teleport(x, y, z)

    # Output ----------------------------------------------------------------

    def message(self, text):
        """Show a line in chat (only you see it)."""
        self.game.system_message(text)

    def show_message(self, text):
        """Show a short popup at the top of the screen."""
        self.game.show_message(text)

    def play_sound(self, name):
        self.game.play_sfx(name)

    def log(self, text):
        print(f"[{self.mod['name']}] {text}")


class ClassiRenderMC(ShowBase):
    def __init__(self, username="Player"):
        super().__init__()

        self.username = self.clean_username(username)
        self.disableMouse()

        self.settings = self.load_settings()

        self.grassDepth = 2
        self.cobblestoneDepth = 10
        self.worldTopZ = 0
        self.worldDepth = self.grassDepth + self.cobblestoneDepth
        self.worldBottomZ = self.worldTopZ - self.worldDepth + 1
        self.voidZ = self.worldTopZ - self.worldDepth - VOID_DEPTH
        self.renderDistance = int(self.settings.get("renderDistance", 4))

        self.playerHeight = 1.8
        self.playerRadius = 0.34

        self.playerSpeed = float(self.settings.get("playerSpeed", 6.0))
        self.jumpPower = float(self.settings.get("jumpPower", 8.5))
        self.gravityStrength = float(self.settings.get("gravityStrength", 22.0))
        self.mouseSensitivity = float(self.settings.get("mouseSensitivity", 0.14))
        self.maxRayDistance = float(self.settings.get("maxRayDistance", 7.0))
        self.chatVisibleSeconds = float(self.settings.get("chatVisibleSeconds", 10))
        self.showFps = bool(self.settings.get("showFps", False))
        self.fov = float(self.settings.get("fov", 75))
        self.uiScale = float(self.settings.get("uiScale", 1.0))
        self.soundVolume = float(self.settings.get("soundVolume", 1.0))

        self.rayStep = 0.03
        self.maxDeltaTime = 0.05

        self.playerPos = Vec3(*SPAWN_POS)
        self.velocityZ = 0.0
        self.onGround = False
        self.stepDistance = 0.0

        self.hotbar = list(HOTBAR_BLOCKS)
        self.flying = False
        self.lastSpaceTime = 0.0
        self.hotbarIndex = 0
        self.hotbarNameTimer = 0.0

        self.keys = {}
        # self.blocks holds every block in loaded chunks; chunkBlocks splits it per chunk.
        self.blocks = {}
        self.chunkBlocks = {}
        self.chunkNodes = {}
        self.chunkQueue = []
        self.dirtyChunks = set()
        self.lastChunkCenter = None
        self.flatWorld = True
        # Only blocks the player changed are saved: {chunk: {pos: block or air}}.
        self.worldEdits = {}
        self.pendingBlockUpdates = deque()
        # Highest sky-blocking block per column, per chunk: {chunk: {(x, y): z}}.
        self.chunkTops = {}
        # Light sources {pos: level}, the light each one casts, and all light combined.
        self.lamps = {}
        self.lampLight = {}
        self.blockLight = {}

        self.remote_players = {}
        self.remote_player_nodes = {}
        self.remote_player_names = {}

        self.hoveredBlock = None
        self.hoverOverlay = None

        self.inWorld = False
        self.currentWorld = None
        self.currentWorldMeta = {}
        self.currentWorldName = None
        self.waitingForWorld = False
        self.pendingWorldBlocks = None
        self.autosaveTimer = AUTOSAVE_SECONDS
        self.titleCameraAngle = 0.0

        self.menuOpen = False
        self.menuRoot = None
        self.menuPanel = None
        self.menuBack = None
        self.createWorldEntry = None
        self.worldsPage = 0
        self.settingsTab = 0
        self.resourcePacks = {}
        self.mods = []
        self.modCommands = {}
        self.modHandlers = {event: [] for event in MOD_EVENTS}
        self.pendingModEvents = deque()
        self.optionWidgets = {}

        self.messageTimer = 0

        self.chatOpen = False
        self.chatEntry = None
        self.chatLines = []
        self.chatVisibleTimer = 0.0

        self.lan = LanManager(self)

        self.load_textures()
        self.load_sounds()
        self.reload_resources()
        self.setup_window()
        self.setup_controls()
        self.create_ui()
        self.load_mods()

        # The title screen shows a slowly orbiting view of a default world.
        # Save the open world if the window is closed.
        self.exitFunc = self.on_exit

        self.taskMgr.add(self.update, "update")
        self.taskMgr.add(self.lan_update_task, "lan_update_task")

        self.show_title()

    def ui(self, value):
        return value * self.uiScale

    def load_settings(self):
        settings = dict(DEFAULT_SETTINGS)

        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as file:
                    loaded = json.load(file)

                if isinstance(loaded, dict):
                    settings.update(loaded)
            except Exception as e:
                print("Failed to read settings.json:", e)

        self.save_settings_file(settings)
        return settings

    def save_settings_file(self, settings=None):
        if settings is None:
            settings = self.settings

        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as file:
                json.dump(settings, file, indent=4)
        except Exception as e:
            print("Failed to save settings.json:", e)

    def apply_setting(self, key, value):
        self.settings[key] = value

        if key == "fov":
            self.fov = float(value)
            self.camLens.setFov(self.fov)

        elif key == "uiScale":
            self.uiScale = float(value)
            self.refresh_hud_scale()

        elif key == "mouseSensitivity":
            self.mouseSensitivity = float(value)

        elif key == "playerSpeed":
            self.playerSpeed = float(value)

        elif key == "jumpPower":
            self.jumpPower = float(value)

        elif key == "gravityStrength":
            self.gravityStrength = float(value)

        elif key == "maxRayDistance":
            self.maxRayDistance = float(value)

        elif key == "chatVisibleSeconds":
            self.chatVisibleSeconds = float(value)

        elif key == "soundVolume":
            self.soundVolume = float(value)

        elif key == "renderDistance":
            self.renderDistance = int(value)
            self.lastChunkCenter = None
            self.update_fog()

        elif key == "showFps":
            self.showFps = bool(value)

            if not self.showFps and hasattr(self, "fpsText"):
                self.fpsText.setText("")

        self.save_settings_file()

    def clean_username(self, username):
        clean = ""

        for c in username:
            if c.isalnum() or c == "_":
                clean += c

        if not clean:
            clean = "Player"

        return clean[:16]

    def get_local_ip(self):
        return get_local_ip()

    def format_address(self, address, port):
        return address if is_web_address(address) or not port else f"{address}:{port}"

    def setup_window(self):
        if os.path.isfile(ICON_FILE):
            props = WindowProperties()
            props.setIconFilename(Filename.fromOsSpecific(os.path.abspath(ICON_FILE)))
            self.win.requestProperties(props)

        self.win.setClearColor(SKY_COLOR)
        self.camLens.setNearFar(0.01, 500)
        self.camLens.setFov(self.fov)

        # Fog fades distant chunks into the sky so the loading edge isn't visible.
        self.fog = Fog("distance-fog")
        self.fog.setColor(*SKY_COLOR[:3])
        self.render.setFog(self.fog)

        # All chunk meshes live under one node that runs the lighting shader.
        self.chunkRoot = self.render.attachNewNode("chunks")

        if self.win.getGsg().getSupportsBasicShaders():
            shader = Shader.make(Shader.SL_GLSL, CHUNK_VERTEX_SHADER, CHUNK_FRAGMENT_SHADER)
            self.chunkRoot.setShader(shader)
        else:
            print("Shaders aren't supported on this graphics card, so lamp light is off.")

        self.chunkRoot.setShaderInput("daylight", Vec3(1, 1, 1))
        self.chunkRoot.setShaderInput("lampTint", Vec3(*LAMP_TINT))
        self.chunkRoot.setShaderInput("fogColor", Vec3(*SKY_COLOR[:3]))
        self.chunkRoot.setShaderInput("fogRange", Vec2(50, 100))
        self.update_fog()

        self.set_mouse_captured(True)

    def setup_controls(self):
        # Without this, holding Shift turns "w" into "shift-w" and movement stops.
        self.buttonThrowers[0].node().setModifierButtons(ModifierButtons())
        self.mouseWatcherNode.setModifierButtons(ModifierButtons())

        for key in ["w", "a", "s", "d", "space", "shift"]:
            self.accept(key, self.set_key, [key, True])
            self.accept(key + "-up", self.set_key, [key, False])

        self.accept("space", self.on_space_pressed)
        self.accept("mouse1", self.break_block)
        self.accept("mouse3", self.place_block)
        self.accept("mouse2", self.pick_block)
        self.accept("wheel_up", self.scroll_hotbar, [-1])
        self.accept("wheel_down", self.scroll_hotbar, [1])

        for i in range(HOTBAR_SIZE):
            self.accept(str(i + 1), self.select_hotbar_slot, [i])

        self.accept("escape", self.toggle_menu)
        self.accept("f1", self.take_screenshot)
        self.accept("f3", self.toggle_fps)
        self.accept("t", self.open_chat)
        self.accept("/", self.open_chat, ["/"])

    def on_space_pressed(self):
        """Jump, and double-tap to toggle flying."""
        self.set_key("space", True)

        if not self.inWorld or self.menuOpen or self.chatOpen:
            return

        now = time.time()

        if now - self.lastSpaceTime < DOUBLE_TAP_SECONDS:
            self.flying = not self.flying
            self.velocityZ = 0.0
            self.lastSpaceTime = 0.0
        else:
            self.lastSpaceTime = now

    def set_key(self, key, value):
        self.keys[key] = value

    def load_texture(self, path):
        tex = self.loader.loadTexture(path)

        if hasattr(Texture, "FTNearest"):
            tex.setMagfilter(Texture.FTNearest)
            tex.setMinfilter(Texture.FTNearest)
        else:
            tex.setMagfilter(Texture.FT_nearest)
            tex.setMinfilter(Texture.FT_nearest)

        return tex

    def load_textures(self):
        self.textures = {}
        self.generatedImages = {}

        for key in list(TEXTURE_FILES) + list(GENERATED_TEXTURES):
            tex = Texture(key)
            self.load_default_texture(tex, key)
            self.textures[key] = tex

    def load_default_texture(self, tex, key):
        if key in MOD_TEXTURE_FILES:
            self.read_texture(tex, MOD_TEXTURE_FILES[key])
            return

        if key in TEXTURE_FILES:
            self.read_texture(tex, os.path.join(RESOURCES_DIR, TEXTURE_FILES[key]))
            return

        if key not in self.generatedImages:
            self.generatedImages[key] = paint_texture(key)

        tex.load(self.generatedImages[key])
        tex.setMagfilter(Texture.FTNearest)
        tex.setMinfilter(Texture.FTNearest)

    def read_texture(self, tex, path):
        try:
            ok = tex.read(Filename.fromOsSpecific(path))
        except Exception:
            ok = False

        tex.setMagfilter(Texture.FTNearest)
        tex.setMinfilter(Texture.FTNearest)
        return ok

    # ------------------------------------------------------------------
    # Resource packs
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Mods
    # ------------------------------------------------------------------

    def scan_mods(self):
        """Mods are mods/<name>/mod.py (with optional mod.json) or single mods/<name>.py files."""
        mods = []

        try:
            entries = sorted(os.listdir(MODS_DIR), key=str.lower)
        except OSError:
            return mods

        for entry in entries:
            path = os.path.join(MODS_DIR, entry)

            if entry.startswith((".", "_")):
                continue

            if os.path.isdir(path) and os.path.isfile(os.path.join(path, "mod.py")):
                mod_id, folder, script = entry, path, os.path.join(path, "mod.py")
            elif entry.endswith(".py") and os.path.isfile(path):
                mod_id, folder, script = entry[:-3], MODS_DIR, path
            else:
                continue

            mod = {"id": mod_id, "name": mod_id, "version": "", "description": "", "author": "",
                   "path": script, "folder": folder, "status": "Disabled", "error": "", "blocks": []}

            try:
                with open(os.path.join(folder, "mod.json"), "r", encoding="utf-8") as file:
                    info = json.load(file)

                if isinstance(info, dict) and folder != MODS_DIR:
                    for key in ("name", "version", "description", "author"):
                        mod[key] = str(info.get(key) or mod[key])
            except (OSError, ValueError):
                pass

            mods.append(mod)

        return mods

    def load_mods(self):
        try:
            os.makedirs(MODS_DIR, exist_ok=True)
            self.write_mods_readme()
        except OSError as e:
            print("Failed to create mods folder:", e)

        disabled = set(self.settings.get("disabledMods") or [])
        self.mods = self.scan_mods()

        for mod in self.mods:
            if mod["id"] in disabled:
                continue

            try:
                module_name = "classirender_mod_" + "".join(c if c.isalnum() else "_" for c in mod["id"])
                spec = importlib.util.spec_from_file_location(module_name, mod["path"])
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                setup = getattr(module, "setup", None)

                if not callable(setup):
                    raise RuntimeError("mod.py has no setup(api) function")

                setup(ModAPI(self, mod))
                mod["status"] = "Loaded"
            except Exception as e:
                mod["status"] = "Error"
                mod["error"] = f"{type(e).__name__}: {e}"
                print(f"Mod '{mod['id']}' failed to load:")
                traceback.print_exc()

        loaded = [mod["name"] for mod in self.mods if mod["status"] == "Loaded"]

        if loaded:
            print("Loaded mods:", ", ".join(loaded))
            # Let resource packs override textures that mods added.
            self.reload_resources()

    def register_mod_texture(self, key, source, folder):
        if isinstance(source, str) and source.startswith("#"):
            rgb(source)
            GENERATED_TEXTURES[key] = paint_noise(source, 0.04)
        else:
            path = os.path.join(folder, str(source))

            if not os.path.isfile(path):
                raise FileNotFoundError(f"Texture not found: {path}")

            MOD_TEXTURE_FILES[key] = path

        tex = Texture(key)
        self.load_default_texture(tex, key)
        self.textures[key] = tex

    def report_mod_error(self, mod, error):
        print(f"Error in mod '{mod['id']}':")
        traceback.print_exception(error)
        self.system_message(f"Mod {mod['name']} hit an error: {type(error).__name__}: {error}")

    def fire_event(self, name, *args):
        for entry in list(self.modHandlers.get(name, ())):
            mod, handler = entry

            try:
                handler(*args)
            except Exception as e:
                # Stop calling a broken handler, so a bug in "tick" can't spam every frame.
                self.modHandlers[name].remove(entry)
                self.report_mod_error(mod, e)

    def queue_event(self, name, *args):
        """Thread-safe: fire an event on the main thread next frame."""
        self.pendingModEvents.append((name, args))

    def run_mod_key(self, mod, handler):
        if not self.inWorld or self.menuOpen or self.chatOpen:
            return

        try:
            handler()
        except Exception as e:
            self.report_mod_error(mod, e)

    def write_mods_readme(self):
        events = "\n".join(f"  {event}" for event in MOD_EVENTS)
        text = MODS_README.replace("{events}", events)

        with open(os.path.join(MODS_DIR, "README.txt"), "w", encoding="utf-8") as file:
            file.write(text)

    def open_folder(self, path):
        path = os.path.abspath(path)

        try:
            os.makedirs(path, exist_ok=True)

            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            self.show_message(f"Could not open folder: {e}")

    def write_pack_readme(self):
        path = os.path.join(RESOURCE_PACKS_DIR, "README.txt")

        textures = "\n".join(f"  textures/{key}.png" for key in list(TEXTURE_FILES) + list(GENERATED_TEXTURES))
        sounds = "\n".join(f"  sounds/{name}.wav" for name in SFX_DEFS)

        text = (
            "Put resource packs in this folder, as a folder or a .zip file.\n"
            "Turn them on in Settings > Resource Packs.\n\n"
            "A pack can contain any of these files. Missing ones use the default.\n\n"
            "  pack.json   {\"name\": \"My Pack\", \"description\": \"Shown in the list\"}\n"
            "  pack.png    icon shown in the list\n\n"
            f"Textures (any size, square works best):\n{textures}\n\n"
            f"Sounds (.wav or .ogg):\n{sounds}\n"
        )

        with open(path, "w", encoding="utf-8") as file:
            file.write(text)

    def extract_pack_zip(self, path, entry):
        target = os.path.join(PACK_CACHE_DIR, entry)

        try:
            if not os.path.isdir(target) or os.path.getmtime(target) < os.path.getmtime(path):
                shutil.rmtree(target, ignore_errors=True)

                with zipfile.ZipFile(path) as archive:
                    archive.extractall(target)
        except Exception as e:
            print(f"Failed to open resource pack {entry}:", e)
            return None

        # Many zips wrap everything in a single top-level folder.
        items = [item for item in os.listdir(target) if not item.startswith((".", "__MACOSX"))]

        if (not os.path.exists(os.path.join(target, "pack.json")) and len(items) == 1
                and os.path.isdir(os.path.join(target, items[0]))):
            return os.path.join(target, items[0])

        return target

    def scan_resource_packs(self):
        packs = {}

        try:
            os.makedirs(RESOURCE_PACKS_DIR, exist_ok=True)
            self.write_pack_readme()
            entries = sorted(os.listdir(RESOURCE_PACKS_DIR), key=str.lower)
        except Exception as e:
            print("Failed to read resource packs:", e)
            entries = []

        for entry in entries:
            path = os.path.join(RESOURCE_PACKS_DIR, entry)

            if entry.startswith("."):
                continue

            if os.path.isdir(path):
                root = path
            elif entry.lower().endswith(".zip"):
                root = self.extract_pack_zip(path, entry)
            else:
                continue

            if not root:
                continue

            info = {
                "id": entry,
                "root": root,
                "name": entry[:-4] if entry.lower().endswith(".zip") else entry,
                "description": "",
                "icon": None
            }

            try:
                with open(os.path.join(root, "pack.json"), "r", encoding="utf-8") as file:
                    meta = json.load(file)

                if isinstance(meta, dict):
                    info["name"] = str(meta.get("name") or info["name"])
                    info["description"] = str(meta.get("description") or "")
            except Exception:
                pass

            icon = os.path.join(root, "pack.png")

            if os.path.isfile(icon):
                info["icon"] = icon

            packs[entry] = info

        self.resourcePacks = packs
        return packs

    def get_active_pack_ids(self):
        active = self.settings.get("resourcePacks")

        if not isinstance(active, list):
            return []

        return [pack_id for pack_id in active if pack_id in self.resourcePacks]

    def find_pack_file(self, relative_path):
        """Highest-priority active pack that has this file, or None."""
        for pack_id in self.get_active_pack_ids():
            path = os.path.join(self.resourcePacks[pack_id]["root"], relative_path)

            if os.path.isfile(path):
                return path

        return None

    def reload_resources(self):
        self.scan_resource_packs()

        for key, tex in self.textures.items():
            path = self.find_pack_file(os.path.join("textures", f"{key}.png"))

            if not (path and self.read_texture(tex, path)):
                self.load_default_texture(tex, key)

        self.reload_sounds()

    def reload_sounds(self):
        if self.sfxManagerList:
            self.sfxManagerList[0].clearCache()

        for name in SFX_DEFS:
            path = (self.find_pack_file(os.path.join("sounds", f"{name}.wav"))
                    or self.find_pack_file(os.path.join("sounds", f"{name}.ogg"))
                    or os.path.join(SFX_DIR, f"{name}.wav"))

            try:
                self.sounds[name] = self.loader.loadSfx(Filename.fromOsSpecific(path))
            except Exception as e:
                print(f"Failed to load sound {name}:", e)

    # ------------------------------------------------------------------
    # Sound
    # ------------------------------------------------------------------

    def load_sounds(self):
        self.sounds = {}
        # Network threads queue sounds here; the main loop plays them.
        self.pendingSfx = deque()

        if not self.sfxManagerList or not self.sfxManagerList[0].isValid():
            print("No audio device could be opened, so sounds are disabled. "
                  "On Linux with PipeWire, installing pipewire-alsa usually fixes this.")

        try:
            os.makedirs(SFX_DIR, exist_ok=True)
        except Exception as e:
            print("Failed to create sound folder:", e)
            return

        for name, definition in SFX_DEFS.items():
            path = f"{SFX_DIR}/{name}.wav"

            try:
                write_wav(path, synth_sfx(definition))
            except Exception as e:
                print(f"Failed to make sound {name}:", e)

    def play_sfx(self, name, volume=1.0, rate=1.0):
        sound = self.sounds.get(name)

        if sound is None or self.soundVolume <= 0 or volume <= 0:
            return

        sound.setVolume(max(0.0, min(1.0, volume * self.soundVolume)))
        sound.setPlayRate(rate)
        sound.play()

    def queue_sfx(self, name, pos=None):
        """Thread-safe: play a sound on the next frame, quieter the further pos is."""
        self.pendingSfx.append((name, pos))

    def play_pending_sfx(self):
        while self.pendingSfx:
            name, pos = self.pendingSfx.popleft()
            volume = 1.0

            if pos is not None:
                if not self.inWorld:
                    continue

                x, y, z = pos
                distance = (self.playerPos - Vec3(x + 0.5, y + 0.5, z + 0.5)).length()
                volume = 1.0 - distance / REMOTE_SFX_RANGE

            self.play_sfx(name, volume, random.uniform(0.92, 1.08))

    def get_break_sound(self, block):
        name = f"break_{BLOCK_DEFS.get(block, {}).get('sound', 'stone')}"
        return name if name in self.sounds else "break_stone"

    def play_step_sound(self, volume=1.0):
        x = math.floor(self.playerPos.x)
        y = math.floor(self.playerPos.y)
        z = math.floor(self.playerPos.z - 0.1)

        block = self.blocks.get((x, y, z), BLOCK_STONE)
        name = f"step_{BLOCK_DEFS.get(block, {}).get('sound', 'stone')}"

        if name not in self.sounds:
            name = "step_stone"

        self.play_sfx(name, volume, random.uniform(0.85, 1.15))

    def get_world_display_name(self):
        return self.currentWorldName or "ClassiRenderMC World"

    def get_texture_key(self, block, direction):
        info = BLOCK_DEFS.get(block) or BLOCK_DEFS[BLOCK_STONE]

        if direction[2] == 1:
            return info["top"]

        if direction[2] == -1:
            return info["bottom"]

        return info["side"]

    def get_texture_for_face(self, block, direction):
        return self.textures[self.get_texture_key(block, direction)]

    # ------------------------------------------------------------------
    # Chunks
    # ------------------------------------------------------------------

    def update_fog(self):
        if not hasattr(self, "fog"):
            return

        distance = self.renderDistance * CHUNK_SIZE
        self.fog.setLinearRange(distance * 0.55, distance * 0.95)
        self.chunkRoot.setShaderInput("fogRange", Vec2(distance * 0.55, distance * 0.95))

    def chunk_key(self, x, y):
        return math.floor(x) // CHUNK_SIZE, math.floor(y) // CHUNK_SIZE

    def chunk_in_border(self, key):
        half = WORLD_BORDER_CHUNKS // 2
        return -half <= key[0] < half and -half <= key[1] < half

    def reset_chunks(self, flat, edits):
        """Unload everything and switch worlds.

        flat=False means no generated ground: the edits are the whole world (used for
        worlds saved before chunks existed, and while joining LAN)."""
        for node in self.chunkNodes.values():
            node.removeNode()

        self.chunkNodes.clear()
        self.chunkBlocks.clear()
        self.blocks = {}
        self.chunkQueue = []
        self.dirtyChunks.clear()
        self.lastChunkCenter = None
        self.flatWorld = flat
        self.worldEdits = {}
        self.chunkTops.clear()
        self.lamps.clear()
        self.lampLight.clear()
        self.blockLight = {}

        for (x, y, z), block in edits.items():
            self.worldEdits.setdefault(self.chunk_key(x, y), {})[(x, y, z)] = block

    def get_all_edits(self):
        return {pos: block for chunk in self.worldEdits.values() for pos, block in chunk.items()}

    def neighbor_chunks(self, key):
        cx, cy = key
        return [(cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)]

    def load_chunk(self, key):
        if self.flatWorld:
            blocks = generate_chunk(key[0], key[1], self.worldTopZ, self.worldBottomZ)
        else:
            blocks = {}

        edits = self.worldEdits.get(key)

        if edits:
            for pos, block in edits.items():
                if block == BLOCK_AIR:
                    blocks.pop(pos, None)
                else:
                    blocks[pos] = block

            # Neighbours guessed this chunk's edge from the terrain, so redraw them.
            for neighbor in self.neighbor_chunks(key):
                if neighbor in self.chunkBlocks:
                    self.dirtyChunks.add(neighbor)

        self.chunkBlocks[key] = blocks
        self.blocks.update(blocks)
        self.chunkTops[key] = self.compute_chunk_tops(blocks)

        for pos, block in blocks.items():
            if block in LIGHT_LEVELS:
                self.lamps[pos] = LIGHT_LEVELS[block]

        if self.lamps:
            x0, y0 = key[0] * CHUNK_SIZE, key[1] * CHUNK_SIZE
            self.relight_near(x0, y0, x0 + CHUNK_SIZE - 1, y0 + CHUNK_SIZE - 1)

        self.build_chunk_mesh(key)
        self.dirtyChunks.discard(key)

    def unload_chunk(self, key):
        for pos in self.chunkBlocks.pop(key, {}):
            self.blocks.pop(pos, None)

        self.chunkTops.pop(key, None)
        lamps_here = [pos for pos in self.lamps if self.chunk_key(pos[0], pos[1]) == key]

        for pos in lamps_here:
            del self.lamps[pos]

        if lamps_here:
            x0, y0 = key[0] * CHUNK_SIZE, key[1] * CHUNK_SIZE
            self.relight_near(x0, y0, x0 + CHUNK_SIZE - 1, y0 + CHUNK_SIZE - 1)

        node = self.chunkNodes.pop(key, None)

        if node:
            node.removeNode()

        self.dirtyChunks.discard(key)

    def load_chunks_around(self, x, y, radius):
        """Load nearby chunks right away, e.g. so the player has ground to stand on."""
        cx, cy = self.chunk_key(x, y)

        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                key = (cx + dx, cy + dy)

                if key not in self.chunkBlocks and self.chunk_in_border(key):
                    self.load_chunk(key)

    def update_chunks(self, x, y):
        center = self.chunk_key(x, y)
        radius = self.renderDistance

        if center != self.lastChunkCenter:
            self.lastChunkCenter = center

            for key in list(self.chunkBlocks):
                if max(abs(key[0] - center[0]), abs(key[1] - center[1])) > radius + 1:
                    self.unload_chunk(key)

            wanted = [
                (center[0] + dx, center[1] + dy)
                for dx in range(-radius, radius + 1)
                for dy in range(-radius, radius + 1)
                if dx * dx + dy * dy <= radius * radius + radius
            ]

            # Farthest first, so pop() takes the nearest.
            self.chunkQueue = sorted(
                (key for key in wanted if key not in self.chunkBlocks and self.chunk_in_border(key)),
                key=lambda key: (key[0] - center[0]) ** 2 + (key[1] - center[1]) ** 2,
                reverse=True
            )

        # Edited chunks redraw straight away; new chunks load within a time budget.
        while self.dirtyChunks:
            key = self.dirtyChunks.pop()

            if key in self.chunkBlocks:
                self.build_chunk_mesh(key)

        start = time.perf_counter()

        while self.chunkQueue and time.perf_counter() - start < CHUNK_LOAD_BUDGET:
            key = self.chunkQueue.pop()

            if key not in self.chunkBlocks:
                self.load_chunk(key)

    def is_generated_solid(self, x, y, z):
        """Best guess for blocks in chunks that aren't loaded yet."""
        return self.flatWorld and self.worldBottomZ <= z <= self.worldTopZ

    # ------------------------------------------------------------------
    # Lighting
    # ------------------------------------------------------------------

    def compute_chunk_tops(self, blocks):
        tops = {}

        for (x, y, z), block in blocks.items():
            if block not in SKY_THROUGH and z > tops.get((x, y), z - 1):
                tops[(x, y)] = z

        return tops

    def column_top(self, x, y):
        """Height of the highest block that blocks sky light in this column."""
        tops = self.chunkTops.get((x // CHUNK_SIZE, y // CHUNK_SIZE))

        if tops is None:
            return self.worldTopZ if self.flatWorld else self.worldBottomZ - 1

        return tops.get((x, y), self.worldBottomZ - 1)

    def update_column_top(self, x, y, z, block):
        tops = self.chunkTops.get(self.chunk_key(x, y))

        if tops is None:
            return

        top = tops.get((x, y), self.worldBottomZ - 1)
        blocks_sky = block != BLOCK_AIR and block not in SKY_THROUGH

        if blocks_sky and z > top:
            tops[(x, y)] = z
        elif not blocks_sky and z == top:
            # The top block was removed: look down for the next one.
            tops.pop((x, y), None)

            for below in range(z - 1, self.worldBottomZ - 1, -1):
                other = self.blocks.get((x, y, below))

                if other and other not in SKY_THROUGH:
                    tops[(x, y)] = below
                    break

    def compute_lamp_light(self, origin, level):
        """Flood light out from a lamp through air: {air cell: light level}."""
        light = {}
        queue = deque()
        ox, oy, oz = origin

        for dx, dy, dz in LIGHT_DIRECTIONS:
            cell = (ox + dx, oy + dy, oz + dz)

            if cell not in self.blocks:
                light[cell] = level - 1
                queue.append(cell)

        while queue:
            cell = queue.popleft()
            next_level = light[cell] - 1

            if next_level <= 0:
                continue

            x, y, z = cell

            for dx, dy, dz in LIGHT_DIRECTIONS:
                neighbor = (x + dx, y + dy, z + dz)

                if neighbor in self.blocks or light.get(neighbor, 0) >= next_level:
                    continue

                light[neighbor] = next_level
                queue.append(neighbor)

        return light

    def relight_near(self, x0, y0, x1, y1, z0=None, z1=None):
        """Recompute every lamp whose light could reach this box, and redraw what changed."""
        reach = LIGHT_MAX
        changed = [
            pos for pos in self.lamps
            if x0 - reach <= pos[0] <= x1 + reach and y0 - reach <= pos[1] <= y1 + reach
            and (z0 is None or z0 - reach <= pos[2] <= z1 + reach)
        ]
        removed = [pos for pos in self.lampLight if pos not in self.lamps]

        if not changed and not removed:
            return

        touched = set()

        for pos in removed:
            touched.update(self.lampLight.pop(pos))

        for pos in changed:
            touched.update(self.lampLight.get(pos, ()))
            self.lampLight[pos] = self.compute_lamp_light(pos, self.lamps[pos])
            touched.update(self.lampLight[pos])

        combined = {}

        for light in self.lampLight.values():
            for cell, level in light.items():
                if level > combined.get(cell, 0):
                    combined[cell] = level

        self.blockLight = combined

        for x, y, _ in touched:
            key = (x // CHUNK_SIZE, y // CHUNK_SIZE)

            if key in self.chunkBlocks:
                self.dirtyChunks.add(key)

    def build_chunk_mesh(self, key):
        """Turn a chunk into one mesh per texture, with only the faces next to air."""
        old = self.chunkNodes.pop(key, None)

        if old:
            old.removeNode()

        blocks = self.chunkBlocks.get(key)

        if not blocks:
            return

        all_blocks = self.blocks
        loaded = self.chunkBlocks
        block_light = self.blockLight
        bottom_z = self.worldBottomZ
        origin_x, origin_y = key[0] * CHUNK_SIZE, key[1] * CHUNK_SIZE
        meshes = {}

        for (x, y, z), block in blocks.items():
            for direction, corners in FACE_MESH:
                dx, dy, dz = direction
                nx, ny, nz = x + dx, y + dy, z + dz

                if (nx, ny, nz) in all_blocks:
                    continue

                if dz == -1 and z == bottom_z:
                    continue

                if dz == 0:
                    neighbor = (nx // CHUNK_SIZE, ny // CHUNK_SIZE)

                    if neighbor != key and neighbor not in loaded and self.is_generated_solid(nx, ny, nz):
                        continue

                tex_key = self.get_texture_key(block, direction)
                mesh = meshes.get(tex_key)

                if mesh is None:
                    vdata = GeomVertexData(tex_key, GeomVertexFormat.getV3c4t2(), Geom.UHStatic)
                    mesh = [
                        vdata,
                        GeomVertexWriter(vdata, "vertex"),
                        GeomVertexWriter(vdata, "color"),
                        GeomVertexWriter(vdata, "texcoord"),
                        GeomTriangles(Geom.UHStatic),
                        0
                    ]
                    meshes[tex_key] = mesh

                _, vertex, color, texcoord, triangles, count = mesh

                # Light comes from the air cell the face looks into.
                if block in LIGHT_LEVELS:
                    sky, glow = 1.0, 1.0
                else:
                    sky = FACE_SHADE[direction]

                    if nz <= self.column_top(nx, ny):
                        sky *= SHADOW_BRIGHTNESS

                    glow = block_light.get((nx, ny, nz), 0) / LIGHT_MAX * LAMP_GLOW

                lx, ly = x - origin_x, y - origin_y

                for (ox, oy, oz), (u, v) in zip(corners, FACE_UVS):
                    vertex.addData3(lx + ox, ly + oy, z + oz)
                    color.addData4(sky, sky, sky, glow)
                    texcoord.addData2(u, v)

                triangles.addVertices(count, count + 1, count + 2)
                triangles.addVertices(count, count + 2, count + 3)
                mesh[5] = count + 4

        node = GeomNode(f"chunk-{key[0]}-{key[1]}")

        for tex_key, (vdata, _, _, _, triangles, _) in meshes.items():
            geom = Geom(vdata)
            geom.addPrimitive(triangles)
            node.addGeom(geom, RenderState.make(TextureAttrib.make(self.textures[tex_key])))

        # Local vertex positions keep the mesh precise far from the origin.
        path = self.chunkRoot.attachNewNode(node)
        path.setPos(origin_x, origin_y, 0)
        self.chunkNodes[key] = path

    def set_block(self, x, y, z, block):
        """Change one block (BLOCK_AIR removes it), remember the edit, and redraw."""
        pos = (x, y, z)
        key = self.chunk_key(x, y)
        self.worldEdits.setdefault(key, {})[pos] = block

        chunk = self.chunkBlocks.get(key)

        if chunk is None:
            return

        old_block = chunk.get(pos)

        if block == BLOCK_AIR:
            chunk.pop(pos, None)
            self.blocks.pop(pos, None)
        else:
            chunk[pos] = block
            self.blocks[pos] = block

        self.dirtyChunks.add(key)
        self.update_column_top(x, y, z, block)

        if old_block in LIGHT_LEVELS:
            self.lamps.pop(pos, None)

        if block in LIGHT_LEVELS:
            self.lamps[pos] = LIGHT_LEVELS[block]

        if self.lamps or self.lampLight:
            self.relight_near(x, y, x, y, z, z)

        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            neighbor = self.chunk_key(x + dx, y + dy)

            if neighbor != key and neighbor in self.chunkBlocks:
                self.dirtyChunks.add(neighbor)

    def queue_block_update(self, x, y, z, block):
        """Thread-safe: apply a block change from the network on the main thread."""
        self.pendingBlockUpdates.append((x, y, z, block))

    def apply_pending_block_updates(self):
        while self.pendingBlockUpdates:
            x, y, z, block = self.pendingBlockUpdates.popleft()
            old_block = self.blocks.get((x, y, z))
            self.set_block(x, y, z, block)

            if block == BLOCK_AIR:
                if old_block:
                    self.queue_sfx(self.get_break_sound(old_block), (x, y, z))
            else:
                self.queue_sfx("place", (x, y, z))

    def create_hover_overlay(self):
        overlay = self.render.attachNewNode("hover-overlay")
        overlay.setTransparency(TransparencyAttrib.M_alpha)
        overlay.setColor(1, 1, 1, 0.28)
        overlay.setBin("fixed", 40)
        overlay.setDepthWrite(False)
        overlay.hide()

        for direction, h, p, r in FACE_DEFS:
            cm = CardMaker("hover-face")
            cm.setFrame(-0.505, 0.505, -0.505, 0.505)

            face = overlay.attachNewNode(cm.generate())

            dx, dy, dz = direction
            face.setPos(0.5 + dx * 0.505, 0.5 + dy * 0.505, 0.5 + dz * 0.505)
            face.setHpr(h, p, r)
            face.setTwoSided(True)
            face.setTransparency(TransparencyAttrib.M_alpha)
            face.setColor(1, 1, 1, 0.28)
            face.setBin("fixed", 40)
            face.setDepthWrite(False)

        self.hoverOverlay = overlay

    def update_hover_overlay(self):
        if self.menuOpen or self.chatOpen:
            if self.hoverOverlay:
                self.hoverOverlay.hide()

            return

        hit, empty = self.raycast()

        if hit is None:
            self.hoveredBlock = None

            if self.hoverOverlay:
                self.hoverOverlay.hide()

            return

        if self.hoverOverlay is None:
            self.create_hover_overlay()

        if hit != self.hoveredBlock:
            self.hoveredBlock = hit
            x, y, z = hit
            self.hoverOverlay.setPos(x, y, z)

        self.hoverOverlay.show()

    def block_overlaps_player(self, x, y, z):
        player_min_x = self.playerPos.x - self.playerRadius
        player_max_x = self.playerPos.x + self.playerRadius
        player_min_y = self.playerPos.y - self.playerRadius
        player_max_y = self.playerPos.y + self.playerRadius
        player_min_z = self.playerPos.z
        player_max_z = self.playerPos.z + self.playerHeight

        block_min_x = x
        block_max_x = x + 1
        block_min_y = y
        block_max_y = y + 1
        block_min_z = z
        block_max_z = z + 1

        overlaps_x = player_min_x < block_max_x and player_max_x > block_min_x
        overlaps_y = player_min_y < block_max_y and player_max_y > block_min_y
        overlaps_z = player_min_z < block_max_z and player_max_z > block_min_z

        return overlaps_x and overlaps_y and overlaps_z

    # ------------------------------------------------------------------
    # UI helpers
    # ------------------------------------------------------------------

    def set_mouse_captured(self, captured):
        props = WindowProperties()
        props.setCursorHidden(captured)

        if captured:
            props.setMouseMode(WindowProperties.M_relative)
        else:
            props.setMouseMode(WindowProperties.M_absolute)

        self.win.requestProperties(props)

    def make_label(self, parent, text, pos, scale=UI_TEXT_SCALE, fg=UI_TEXT, align=TextNode.ACenter):
        return DirectLabel(
            parent=parent,
            text=text,
            text_scale=scale,
            text_fg=fg,
            text_align=align,
            text_shadow=UI_SHADOW,
            frameColor=(0, 0, 0, 0),
            pos=(pos[0], 0, pos[1])
        )

    def make_button(self, parent, text, pos, width, command, extra_args=None,
                    height=0.11, colors=UI_BUTTON, text_scale=UI_TEXT_SCALE):
        return DirectButton(
            parent=parent,
            text=text,
            text_scale=text_scale,
            text_fg=UI_TEXT,
            text_pos=(0, -text_scale * 0.35),
            frameSize=(-width / 2, width / 2, -height / 2, height / 2),
            frameColor=colors,
            relief=DGG.FLAT,
            pos=(pos[0], 0, pos[1]),
            command=command,
            extraArgs=extra_args or []
        )

    def make_panel(self, width, height, title, subtitle=None):
        # Keep the panel on screen even at large UI scales.
        scale = min(self.uiScale, 1.9 / height, 1.92 * self.getAspectRatio() / width)

        panel = DirectFrame(
            parent=self.menuRoot,
            frameColor=UI_PANEL,
            frameSize=(-width / 2, width / 2, -height / 2, height / 2),
            relief=DGG.FLAT,
            scale=scale
        )

        top = height / 2
        self.make_label(panel, title, (0, top - 0.13), scale=0.08)

        DirectFrame(
            parent=panel,
            frameColor=UI_ACCENT,
            frameSize=(-width / 2 + 0.08, width / 2 - 0.08, -0.004, 0.004),
            relief=DGG.FLAT,
            pos=(0, 0, top - 0.18)
        )

        if subtitle:
            self.make_label(panel, subtitle, (0, top - 0.25), scale=0.042, fg=UI_TEXT_MUTED)

        return panel

    def make_hud_box(self, parent, align=TextNode.ACenter, scale=0.042, wordwrap=None):
        box = DirectLabel(
            parent=parent,
            text=" ",
            text_scale=scale,
            text_fg=UI_TEXT,
            text_align=align,
            text_shadow=UI_SHADOW,
            text_wordwrap=wordwrap,
            frameColor=UI_HUD_BG,
            relief=DGG.FLAT,
            pad=(0.02, 0.015)
        )
        box.hide()
        return box

    def set_hud_box_text(self, box, text):
        if not text:
            box.hide()
            return

        box["text"] = text
        box.resetFrameSize()
        box.show()

    # ------------------------------------------------------------------
    # HUD
    # ------------------------------------------------------------------

    def create_ui(self):
        # Anchor nodes keep HUD elements pinned to screen edges at any aspect ratio.
        self.hudCenter = self.aspect2d.attachNewNode("hud-center")
        self.hudTopLeft = self.a2dTopLeft.attachNewNode("hud-top-left")
        self.hudTopRight = self.a2dTopRight.attachNewNode("hud-top-right")
        self.hudBottomLeft = self.a2dBottomLeft.attachNewNode("hud-bottom-left")
        self.hudBottomCenter = self.a2dBottomCenter.attachNewNode("hud-bottom-center")
        self.hudPopup = self.aspect2d.attachNewNode("hud-popup")
        self.hudPopup.setBin("gui-popup", 0)
        self.refresh_hud_scale()

        self.crosshair = OnscreenText(
            parent=self.hudCenter,
            text="+",
            pos=(0, -0.025),
            scale=0.07,
            fg=UI_TEXT,
            shadow=UI_SHADOW,
            align=TextNode.ACenter
        )

        self.titleText = OnscreenText(
            parent=self.hudTopLeft,
            text="ClassiRenderMC",
            pos=(0.05, -0.08),
            scale=0.045,
            fg=UI_TEXT,
            shadow=UI_SHADOW,
            align=TextNode.ALeft
        )

        self.statusText = OnscreenText(
            parent=self.hudTopLeft,
            text="",
            pos=(0.05, -0.135),
            scale=0.036,
            fg=UI_TEXT_MUTED,
            shadow=UI_SHADOW,
            align=TextNode.ALeft,
            mayChange=True
        )
        self.lastStatus = None
        self.update_status_text()

        self.fpsText = OnscreenText(
            parent=self.hudTopRight,
            text="",
            pos=(-0.05, -0.08),
            scale=0.04,
            fg=UI_TEXT,
            shadow=UI_SHADOW,
            align=TextNode.ARight,
            mayChange=True
        )

        self.messageBox = self.make_hud_box(self.hudPopup, scale=0.045)
        self.messageBox.setZ(0.72)

        self.chatBox = self.make_hud_box(self.hudBottomLeft, align=TextNode.ALeft, scale=0.038, wordwrap=40)
        self.chatBox.setX(0.07)

        self.create_hotbar()

    def create_hotbar(self):
        slot = HOTBAR_SLOT
        gap = 0.012
        total = HOTBAR_SIZE * slot + (HOTBAR_SIZE - 1) * gap

        self.hotbarRoot = DirectFrame(
            parent=self.hudBottomCenter,
            frameColor=UI_HUD_BG,
            frameSize=(-total / 2 - 0.015, total / 2 + 0.015, -0.015, slot + 0.015),
            relief=DGG.FLAT,
            pos=(0, 0, 0.04)
        )

        # Created before the slots so it draws behind them and shows as a border.
        self.hotbarSelector = DirectFrame(
            parent=self.hotbarRoot,
            frameColor=(1, 1, 1, 0.95),
            frameSize=(-slot / 2 - 0.01, slot / 2 + 0.01, -0.01, slot + 0.01),
            relief=DGG.FLAT
        )

        cm = CardMaker("hotbar-icon")
        cm.setFrame(-slot * 0.36, slot * 0.36, slot * 0.14, slot * 0.86)

        self.hotbarSlots = []

        for i in range(HOTBAR_SIZE):
            x = -total / 2 + slot / 2 + i * (slot + gap)

            frame = DirectFrame(
                parent=self.hotbarRoot,
                frameColor=(0.16, 0.17, 0.20, 0.95),
                frameSize=(-slot / 2, slot / 2, 0, slot),
                relief=DGG.FLAT,
                pos=(x, 0, 0)
            )

            icon = frame.attachNewNode(cm.generate())

            OnscreenText(
                parent=frame,
                text=str(i + 1),
                pos=(slot / 2 - 0.012, 0.012),
                scale=0.03,
                fg=UI_TEXT_MUTED,
                shadow=UI_SHADOW,
                align=TextNode.ARight
            )

            self.hotbarSlots.append((x, icon))

        self.hotbarName = OnscreenText(
            parent=self.hudBottomCenter,
            text="",
            pos=(0, slot + 0.17),
            scale=0.045,
            fg=UI_TEXT,
            shadow=UI_SHADOW,
            align=TextNode.ACenter,
            mayChange=True
        )

        self.update_hotbar()

    def update_hotbar(self):
        if not hasattr(self, "hotbarSlots"):
            return

        for (x, icon), block in zip(self.hotbarSlots, self.hotbar):
            icon.setTexture(self.get_texture_for_face(block, (1, 0, 0)), 1)

        self.hotbarSelector.setX(self.hotbarSlots[self.hotbarIndex][0])

    def show_hotbar_name(self):
        self.hotbarName.setText(BLOCK_NAMES[self.hotbar[self.hotbarIndex]])
        self.hotbarNameTimer = HOTBAR_NAME_SECONDS

    def can_use_hotbar(self):
        return self.inWorld and not self.menuOpen and not self.chatOpen

    def select_hotbar_slot(self, index):
        if not self.can_use_hotbar():
            return

        self.hotbarIndex = index % HOTBAR_SIZE
        self.update_hotbar()
        self.show_hotbar_name()

    def scroll_hotbar(self, delta):
        self.select_hotbar_slot(self.hotbarIndex + delta)

    def pick_block(self):
        """Middle-click: select the looked-at block in the hotbar."""
        if not self.can_use_hotbar():
            return

        hit, _ = self.raycast()
        block = self.blocks.get(hit) if hit else None

        if block in self.hotbar:
            self.hotbarIndex = self.hotbar.index(block)
            self.update_hotbar()
            self.show_hotbar_name()

    def refresh_hud_scale(self):
        if not hasattr(self, "hudCenter"):
            return

        for node in (self.hudCenter, self.hudTopLeft, self.hudTopRight, self.hudBottomLeft,
                     self.hudBottomCenter, self.hudPopup):
            node.setScale(self.uiScale)

    def set_hud_visible(self, visible):
        for node in (self.hudCenter, self.hudTopLeft, self.hudTopRight, self.hudBottomLeft,
                     self.hudBottomCenter):
            if visible:
                node.show()
            else:
                node.hide()

    def get_lan_status_text(self):
        if self.lan.hosting:
            count = len(self.lan.peers)
            players = "player" if count == 1 else "players"
            address = self.lan.public_ip or self.lan.host_ip
            return f"Hosting on {address}:{self.lan.game_port} ({count} {players} joined)"

        if self.lan.client and self.lan.server_addr:
            where = self.format_address(*self.lan.server_addr)

            if self.waitingForWorld:
                return f"Joining {where}..."

            return f"Connected to {where}"

        return "Singleplayer"

    def update_status_text(self):
        parts = [self.username]

        if self.currentWorldName:
            parts.append(self.currentWorldName)

        parts.append(self.get_lan_status_text())
        status = "  |  ".join(parts)

        if status != self.lastStatus:
            self.lastStatus = status
            self.statusText.setText(status)

    def show_message(self, text):
        self.set_hud_box_text(self.messageBox, text)
        self.messageTimer = 3.0
        print(text)

    def add_chat_line(self, text):
        self.chatLines.append(text)

        if len(self.chatLines) > 50:
            self.chatLines = self.chatLines[-50:]

        self.chatVisibleTimer = self.chatVisibleSeconds
        self.update_chat_text()

    def update_chat_text(self):
        if not getattr(self, "chatBox", None):
            return

        if self.chatOpen:
            lines = self.chatLines[-12:]
        elif self.chatVisibleTimer > 0:
            lines = self.chatLines[-8:]
        else:
            lines = []

        self.set_hud_box_text(self.chatBox, "\n".join(lines))

        if lines:
            # Grow upwards: keep the bottom edge of the box just above the chat entry.
            bottom = self.chatBox.getBounds()[2]
            self.chatBox.setZ(0.32 - bottom)

    def receive_chat_message(self, username, message, private=False, target=None):
        # Often called from the network thread, so mods hear about it next frame.
        self.queue_event("chat", username, message)
        if private:
            if username == self.username:
                self.add_chat_line(f"[Whisper to {target}] {message}")
            else:
                self.add_chat_line(f"[Whisper from {username}] {message}")
        else:
            self.add_chat_line(f"<{username}> {message}")

        if username != self.username:
            self.queue_sfx("chat")

    def open_chat(self, initial=""):
        if self.menuOpen or self.chatOpen or not self.inWorld:
            return

        self.chatOpen = True
        self.update_chat_text()
        self.set_mouse_captured(False)

        self.chatEntry = DirectEntry(
            parent=self.hudBottomLeft,
            text="",
            scale=0.042,
            pos=(0.07, 0, 0.24),
            width=40,
            numLines=1,
            focus=1,
            command=self.submit_chat,
            frameColor=(0, 0, 0, 0.6),
            relief=DGG.FLAT,
            pad=(0.4, 0.3),
            text_fg=UI_TEXT,
            initialText=initial
        )
        self.chatEntry.setCursorPosition(len(initial))

        if initial:
            # The key that opened chat may also get typed into it; undo that next frame.
            self.taskMgr.doMethodLater(0, self.fix_chat_prefix, "fix-chat-prefix", extraArgs=[initial])

        self.accept("escape", self.close_chat)

    def fix_chat_prefix(self, initial):
        if self.chatEntry and self.chatEntry.get() == initial * 2:
            self.chatEntry.set(initial)
            self.chatEntry.setCursorPosition(len(initial))

    def close_chat(self):
        if not self.chatOpen:
            return

        self.chatOpen = False

        if self.chatEntry:
            self.chatEntry.destroy()
            self.chatEntry = None

        self.update_chat_text()
        self.set_mouse_captured(True)

        self.ignore("escape")
        self.accept("escape", self.toggle_menu)

    def submit_chat(self, text):
        message = text.strip()
        self.close_chat()

        if not message:
            return

        if message.startswith("/"):
            self.run_command(message[1:])
            return

        if self.lan.client:
            # The host doesn't echo chat back to its sender, so show our own line locally.
            self.receive_chat_message(self.username, message, False)

        self.lan.send_chat(message)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def get_commands(self):
        """name -> (handler, usage, description). Handlers take the argument list."""
        return {
            "help": (self.cmd_help, "/help [command]", "List commands or explain one"),
            "w": (self.cmd_whisper, "/w <player> <message>", "Send a private message"),
            "tp": (self.cmd_tp, "/tp <x> <y> <z> | /tp <player>", "Teleport (~ = relative, z is up)"),
            "spawn": (self.cmd_spawn, "/spawn", "Go back to spawn"),
            "pos": (self.cmd_pos, "/pos", "Show your position and chunk"),
            "setblock": (self.cmd_setblock, "/setblock <x> <y> <z> <block>", "Place or remove (air) one block"),
            "fill": (self.cmd_fill, "/fill <x1> <y1> <z1> <x2> <y2> <z2> <block>",
                     f"Fill a box with a block (max {FILL_LIMIT})"),
            "rd": (self.cmd_render_distance, "/rd <2-12>", "Set render distance in chunks"),
            "speed": (self.cmd_speed, "/speed [value]", "Set walk speed (no value = default)"),
            "list": (self.cmd_list, "/list", "List players online"),
            "save": (self.cmd_save, "/save", "Save the world now"),
            "clear": (self.cmd_clear, "/clear", "Clear the chat"),
            "mods": (self.cmd_mods, "/mods", "List installed mods"),
            **self.modCommands
        }

    COMMAND_ALIASES = {"msg": "w", "tell": "w", "teleport": "tp", "?": "help", "renderdistance": "rd"}

    def system_message(self, text):
        self.add_chat_line(f"[System] {text}")

    def run_command(self, text):
        parts = text.split()

        if not parts:
            return

        name = parts[0].lower()
        name = self.COMMAND_ALIASES.get(name, name)
        command = self.get_commands().get(name)

        if not command:
            self.system_message(f"Unknown command /{name}. Type /help for a list.")
            return

        handler, usage, _ = command

        try:
            handler(parts[1:])
        except CommandUsageError:
            self.system_message(f"Usage: {usage}")
        except CommandError as e:
            self.system_message(str(e))

    def parse_coord(self, text, current):
        """A number, or ~ / ~5 / ~-3 relative to the current value."""
        try:
            if text.startswith("~"):
                return current + (float(text[1:]) if len(text) > 1 else 0.0)

            return float(text)
        except ValueError:
            raise CommandError(f"'{text}' isn't a number")

    def parse_block_coords(self, args):
        current = (self.playerPos.x, self.playerPos.y, self.playerPos.z)
        return tuple(math.floor(self.parse_coord(arg, value)) for arg, value in zip(args, current))

    def parse_block(self, text, allow_air=False):
        name = text.lower()
        name = BLOCK_ALIASES.get(name, name)

        if name == BLOCK_AIR and allow_air:
            return BLOCK_AIR

        if name not in BLOCK_NAMES:
            raise CommandError(f"Unknown block '{text}'. Blocks: air, " + ", ".join(BLOCK_NAMES))

        return name

    def teleport(self, x, y, z):
        limit = WORLD_BORDER - 1
        x = max(-limit, min(limit, x))
        y = max(-limit, min(limit, y))

        self.load_chunks_around(x, y, 1)
        self.playerPos = Vec3(x, y, z)
        self.velocityZ = 0.0
        self.onGround = False

    def cmd_help(self, args):
        commands = self.get_commands()

        if args:
            name = self.COMMAND_ALIASES.get(args[0].lower().lstrip("/"), args[0].lower().lstrip("/"))

            if name not in commands:
                raise CommandError(f"Unknown command /{name}")

            _, usage, description = commands[name]
            self.system_message(f"{usage} - {description}")
            return

        self.system_message("Commands: " + ", ".join(f"/{name}" for name in commands))
        self.system_message("Type /help <command> for details.")

    def cmd_whisper(self, args):
        if len(args) < 2:
            raise CommandUsageError()

        self.lan.send_chat(" ".join(args[1:]), args[0])

    def cmd_tp(self, args):
        if len(args) == 1:
            data = self.remote_players.get(args[0])

            if not data:
                raise CommandError(f"No player called {args[0]} is nearby")

            self.teleport(*data["pos"])
            self.system_message(f"Teleported to {args[0]}")
            return

        if len(args) != 3:
            raise CommandUsageError()

        current = (self.playerPos.x, self.playerPos.y, self.playerPos.z)
        x, y, z = (self.parse_coord(arg, value) for arg, value in zip(args, current))
        self.teleport(x, y, z)
        self.system_message(f"Teleported to {x:.1f}, {y:.1f}, {z:.1f}")

    def cmd_spawn(self, args):
        self.load_chunks_around(SPAWN_POS[0], SPAWN_POS[1], 1)
        self.playerPos = self.get_spawn_position()
        self.velocityZ = 0.0
        self.system_message("Teleported to spawn")

    def cmd_pos(self, args):
        cx, cy = self.chunk_key(self.playerPos.x, self.playerPos.y)
        p = self.playerPos
        self.system_message(f"Position {p.x:.1f}, {p.y:.1f}, {p.z:.1f}  |  Chunk {cx}, {cy}")

    def cmd_setblock(self, args):
        if len(args) != 4:
            raise CommandUsageError()

        x, y, z = self.parse_block_coords(args[:3])
        block = self.parse_block(args[3], allow_air=True)

        self.set_block(x, y, z, block)
        self.lan.send_block_update(x, y, z, block)
        self.system_message(f"Set {x}, {y}, {z} to {block}")

    def cmd_fill(self, args):
        if len(args) != 7:
            raise CommandUsageError()

        x1, y1, z1 = self.parse_block_coords(args[0:3])
        x2, y2, z2 = self.parse_block_coords(args[3:6])
        block = self.parse_block(args[6], allow_air=True)

        xs = range(min(x1, x2), max(x1, x2) + 1)
        ys = range(min(y1, y2), max(y1, y2) + 1)
        zs = range(min(z1, z2), max(z1, z2) + 1)
        count = len(xs) * len(ys) * len(zs)

        if count > FILL_LIMIT:
            raise CommandError(f"That's {count} blocks; the limit is {FILL_LIMIT}")

        for x in xs:
            for y in ys:
                for z in zs:
                    if self.block_overlaps_player(x, y, z) and block != BLOCK_AIR:
                        continue

                    self.set_block(x, y, z, block)
                    self.lan.send_block_update(x, y, z, block)

        self.system_message(f"Filled {count} blocks with {block}")

    def cmd_render_distance(self, args):
        low, high = SETTING_RANGES["renderDistance"]

        try:
            value = int(args[0])
        except (IndexError, ValueError):
            raise CommandUsageError()

        if not low <= value <= high:
            raise CommandError(f"Render distance must be {low}-{high}")

        self.apply_setting("renderDistance", value)
        self.system_message(f"Render distance set to {value} chunks")

    def cmd_speed(self, args):
        low, high = SETTING_RANGES["playerSpeed"]

        if not args:
            value = DEFAULT_SETTINGS["playerSpeed"]
        else:
            value = self.parse_coord(args[0], self.playerSpeed)

            if not low <= value <= high:
                raise CommandError(f"Speed must be {low}-{high}")

        self.apply_setting("playerSpeed", round(value, 3))
        self.system_message(f"Walk speed set to {value:g}")

    def cmd_list(self, args):
        names = [self.username] + sorted(self.remote_players)
        self.system_message(f"{len(names)} online: " + ", ".join(names))

    def cmd_save(self, args):
        if not self.currentWorld:
            raise CommandError("Only the host can save this world")

        self.save_current_world()
        self.system_message("World saved")

    def cmd_mods(self, args):
        if not self.mods:
            self.system_message(f"No mods installed. Put them in the {MODS_DIR} folder.")
            return

        for mod in self.mods:
            version = f" {mod['version']}" if mod["version"] else ""
            self.system_message(f"{mod['name']}{version}: {mod['status']}")

    def cmd_clear(self, args):
        self.chatLines = []
        self.update_chat_text()

    def toggle_fps(self):
        self.apply_setting("showFps", not self.showFps)

    def take_screenshot(self):
        folder = "screenshots"
        os.makedirs(folder, exist_ok=True)

        filename = time.strftime("ClassiRenderMC_%Y-%m-%d_%H-%M-%S.png")
        path = os.path.join(folder, filename)

        self.win.saveScreenshot(Filename.fromOsSpecific(path))
        self.show_message("Screenshot saved")

    # ------------------------------------------------------------------
    # Menus
    # ------------------------------------------------------------------

    def toggle_menu(self):
        if self.chatOpen:
            self.close_chat()
            return

        if not self.menuOpen:
            if self.inWorld:
                self.open_menu()

            return

        # Escape steps back one screen; on the pause menu it resumes the game.
        if self.menuBack:
            self.menuBack()
        elif self.inWorld:
            self.close_menu()

    def open_menu(self):
        if self.menuOpen:
            return

        self.menuOpen = True
        self.set_mouse_captured(False)

        # Full-screen dim backdrop; every menu screen is a child of it.
        self.menuRoot = DirectFrame(
            frameColor=UI_BACKDROP if self.inWorld else UI_TITLE_BACKDROP,
            frameSize=(-4, 4, -1.5, 1.5),
            relief=DGG.FLAT
        )

        self.show_main_menu()

    def close_menu(self):
        self.menuOpen = False

        if self.menuRoot:
            self.menuRoot.destroy()
            self.menuRoot = None

        self.menuPanel = None
        self.menuBack = None
        self.createWorldEntry = None
        self.optionWidgets = {}

        if self.inWorld:
            self.set_mouse_captured(True)

    def clear_menu_panels(self):
        if self.menuPanel:
            self.menuPanel.destroy()
            self.menuPanel = None

        self.menuBack = None
        self.createWorldEntry = None
        self.optionWidgets = {}

    def layout_buttons(self, parent, layout, y, width):
        # layout items are (text, command, colors) or None for a small gap.
        for item in layout:
            if item is None:
                y -= 0.06
                continue

            text, command, colors = item
            self.make_button(parent, text, (0, y), width, command, colors=colors)
            y -= 0.14

    def show_main_menu(self):
        if self.inWorld:
            self.show_pause_menu()
        else:
            self.show_title_screen()

    def show_pause_menu(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        subtitle = self.get_lan_status_text()

        if self.currentWorldName:
            subtitle = f"{self.currentWorldName}  -  {subtitle}"

        layout = [
            ("Back to Game", self.close_menu, UI_BUTTON),
            ("Settings...", self.open_options_menu, UI_BUTTON),
            None
        ]

        if self.lan.hosting:
            layout.append(("Stop Hosting", self.close_lan, UI_BUTTON))
        elif not self.lan.client:
            layout.append(("Host Game...", self.show_host_screen, UI_BUTTON))

        leave_text = "Disconnect" if self.lan.client else "Save and Quit to Title"
        layout += [None, (leave_text, self.quit_to_title, UI_BUTTON_DANGER)]

        # Size the panel to fit however many buttons this menu has.
        content = sum(0.14 if item else 0.06 for item in layout)
        height = content + 0.43

        self.menuPanel = self.make_panel(1.1, height, "Game Menu", subtitle=subtitle)
        self.layout_buttons(self.menuPanel, layout, height / 2 - 0.405, 0.8)

    # ------------------------------------------------------------------
    # Title screen and world selection
    # ------------------------------------------------------------------

    def show_title(self):
        """Leave gameplay (if any) and show the title screen."""
        self.set_hud_visible(False)
        self.hoveredBlock = None

        if self.hoverOverlay:
            self.hoverOverlay.hide()

        self.reset_chunks(True, {})

        self.close_menu()
        self.open_menu()

    def show_title_screen(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        screen = DirectFrame(
            parent=self.menuRoot,
            relief=None,
            scale=min(self.uiScale, 1.3)
        )
        self.menuPanel = screen

        if os.path.isfile(LOGO_FILE):
            OnscreenImage(
                parent=screen,
                image=self.loader.loadTexture(Filename.fromOsSpecific(LOGO_FILE)),
                pos=(0, 0, 0.46),
                scale=(LOGO_HEIGHT * LOGO_ASPECT / 2, 1, LOGO_HEIGHT / 2)
            ).setTransparency(TransparencyAttrib.M_alpha)
        else:
            self.make_label(screen, "ClassiRenderMC", (0, 0.48), scale=0.16)

        self.make_label(screen, f"Playing as {self.username}", (0, 0.07), scale=0.045, fg=UI_TEXT_MUTED)

        layout = [
            ("Singleplayer", self.show_worlds_screen, UI_BUTTON),
            ("Multiplayer...", self.show_available_lan_worlds, UI_BUTTON),
            ("Settings...", self.open_options_menu, UI_BUTTON),
            None,
            ("Quit Game", self.userExit, UI_BUTTON_DANGER)
        ]

        self.layout_buttons(screen, layout, -0.07, 0.9)

    def show_worlds_screen(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        worlds = WorldStore.list_worlds()
        count = len(worlds)
        page_count = max(1, math.ceil(count / WORLDS_PER_PAGE))
        self.worldsPage = max(0, min(self.worldsPage, page_count - 1))

        if count:
            subtitle = f"{count} saved world{'s' if count != 1 else ''}"
        else:
            subtitle = "No saved worlds yet"

        panel = self.make_panel(1.6, 1.35, "Select World", subtitle=subtitle)
        self.menuPanel = panel
        self.menuBack = self.show_title_screen

        if not worlds:
            self.make_label(panel, "Create a new world to start playing.", (0, 0.08),
                            scale=0.045, fg=UI_TEXT_MUTED)
        else:
            start = self.worldsPage * WORLDS_PER_PAGE
            y = 0.27

            for world in worlds[start:start + WORLDS_PER_PAGE]:
                self.make_world_row(panel, world, y)
                y -= 0.17

        if page_count > 1:
            self.make_label(panel, f"Page {self.worldsPage + 1} of {page_count}",
                            (0, -0.40), scale=0.04, fg=UI_TEXT_MUTED)

            prev_button = self.make_button(panel, "<", (-0.62, -0.53), 0.12, self.change_worlds_page, [-1])
            next_button = self.make_button(panel, ">", (0.62, -0.53), 0.12, self.change_worlds_page, [1])

            if self.worldsPage == 0:
                prev_button["state"] = DGG.DISABLED
                prev_button["text_fg"] = UI_TEXT_DISABLED

            if self.worldsPage == page_count - 1:
                next_button["state"] = DGG.DISABLED
                next_button["text_fg"] = UI_TEXT_DISABLED

        self.make_button(panel, "Create New World", (-0.26, -0.53), 0.48, self.show_create_world_screen)
        self.make_button(panel, "Back", (0.26, -0.53), 0.48, self.show_title_screen)

    def make_world_row(self, panel, world, y):
        DirectFrame(
            parent=panel,
            frameColor=(1, 1, 1, 0.05),
            frameSize=(-0.68, 0.68, -0.075, 0.075),
            relief=DGG.FLAT,
            pos=(0, 0, y)
        )

        name = world["name"]

        if len(name) > 24:
            name = name[:23] + "..."

        if world["lastPlayed"]:
            played = time.strftime("%Y-%m-%d %H:%M", time.localtime(world["lastPlayed"]))
        else:
            played = "never"

        self.make_label(panel, name, (-0.63, y + 0.005), scale=0.05, align=TextNode.ALeft)
        self.make_label(panel, f"Last played {played}", (-0.63, y - 0.05),
                        scale=0.034, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        self.make_button(panel, "Play", (0.26, y), 0.26, self.play_world, [world["folder"]],
                         height=0.1, text_scale=0.045)
        self.make_button(panel, "Delete", (0.53, y), 0.22, self.show_delete_world_screen, [world],
                         height=0.1, colors=UI_BUTTON_DANGER, text_scale=0.045)

    def change_worlds_page(self, delta):
        self.worldsPage += delta
        self.show_worlds_screen()

    def suggest_world_name(self):
        names = {world["name"] for world in WorldStore.list_worlds()}
        name = DEFAULT_WORLD_NAME
        number = 2

        while name in names:
            name = f"{DEFAULT_WORLD_NAME} {number}"
            number += 1

        return name

    def show_create_world_screen(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        panel = self.make_panel(1.3, 0.9, "Create New World")
        self.menuPanel = panel
        self.menuBack = self.show_worlds_screen

        self.make_label(panel, "World Name", (-0.5, 0.12), scale=0.042,
                        fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        self.createWorldEntry = DirectEntry(
            parent=panel,
            scale=0.05,
            pos=(-0.5, 0, 0.0),
            width=20,
            numLines=1,
            focus=1,
            initialText=self.suggest_world_name(),
            command=self.create_world,
            frameColor=(0.03, 0.04, 0.05, 1),
            relief=DGG.FLAT,
            pad=(0.3, 0.3),
            text_fg=UI_TEXT
        )

        self.make_button(panel, "Create", (-0.22, -0.28), 0.4, self.submit_create_world)
        self.make_button(panel, "Cancel", (0.22, -0.28), 0.4, self.show_worlds_screen)

    def submit_create_world(self):
        if self.createWorldEntry:
            self.create_world(self.createWorldEntry.get())

    def show_delete_world_screen(self, world):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        panel = self.make_panel(1.3, 0.8, "Delete World?")
        self.menuPanel = panel
        self.menuBack = self.show_worlds_screen

        self.make_label(panel, f"\"{world['name']}\" will be lost forever.", (0, 0.07), scale=0.048)
        self.make_label(panel, "This can't be undone.", (0, -0.02), scale=0.04, fg=UI_TEXT_MUTED)

        self.make_button(panel, "Delete", (-0.22, -0.24), 0.4, self.confirm_delete_world, [world],
                         colors=UI_BUTTON_DANGER_SOLID)
        self.make_button(panel, "Cancel", (0.22, -0.24), 0.4, self.show_worlds_screen)

    def confirm_delete_world(self, world):
        try:
            WorldStore.delete(world["folder"])
            self.show_message(f"Deleted \"{world['name']}\"")
        except (OSError, ValueError) as e:
            self.show_message(f"Couldn't delete world: {e}")

        self.show_worlds_screen()

    # ------------------------------------------------------------------
    # Entering, saving and leaving worlds
    # ------------------------------------------------------------------

    def create_world(self, name):
        name = name.strip()[:32] or DEFAULT_WORLD_NAME
        now = time.time()

        try:
            folder = WorldStore.make_folder(name)
        except OSError as e:
            self.show_message(f"Couldn't create world: {e}")
            return

        meta = {"name": name, "created": now, "lastPlayed": now, "player": None, "format": WORLD_FORMAT}
        self.enter_world({}, True, folder=folder, meta=meta)
        self.save_current_world()

    def play_world(self, folder):
        try:
            meta, blocks = WorldStore.load(folder)
        except (OSError, ValueError, TypeError) as e:
            self.show_message(f"Couldn't load world: {e}")
            return

        # Chunk-format worlds store only edits on top of the flat ground; older worlds
        # stored every block, so they load as-is with no generated ground.
        flat = meta.get("format") == WORLD_FORMAT
        self.enter_world(blocks, flat, folder=folder, meta=dict(meta, format=WORLD_FORMAT))

    def enter_world(self, edits, flat=True, folder=None, meta=None, waiting_for_host=False):
        self.currentWorld = folder
        self.currentWorldMeta = meta or {}
        self.currentWorldName = self.currentWorldMeta.get("name")

        self.reset_chunks(flat, edits)
        # Remember the world type, so a saved pre-chunk world keeps loading without ground.
        self.currentWorldMeta["flat"] = flat

        player = self.currentWorldMeta.get("player") or {}

        if "x" in player:
            self.playerPos = Vec3(float(player["x"]), float(player["y"]), float(player["z"]))
            self.load_chunks_around(self.playerPos.x, self.playerPos.y, 1)
        else:
            self.load_chunks_around(SPAWN_POS[0], SPAWN_POS[1], 1)
            self.playerPos = self.get_spawn_position()

        self.camera.setHpr(float(player.get("h", 0)), float(player.get("p", 0)), 0)

        self.velocityZ = 0.0
        self.onGround = False
        self.flying = bool(player.get("flying", False))
        self.stepDistance = 0.0
        self.keys = {}
        self.waitingForWorld = waiting_for_host
        self.autosaveTimer = AUTOSAVE_SECONDS

        self.chatLines = []
        self.chatVisibleTimer = 0.0

        self.inWorld = True
        self.close_menu()
        self.set_hud_visible(True)
        self.update_chat_text()
        self.fire_event("world_loaded", self.currentWorldName or "")

    def save_current_world(self):
        if not self.inWorld or not self.currentWorld:
            return

        meta = dict(self.currentWorldMeta)
        meta["lastPlayed"] = time.time()
        meta["player"] = {
            "x": self.playerPos.x,
            "y": self.playerPos.y,
            "z": self.playerPos.z,
            "h": self.camera.getH(),
            "p": self.camera.getP(),
            "flying": self.flying
        }

        # Drop data from removed features (seeds, survival, time of day).
        for key in ("seed", "time", "timeFrozen", "gamemode", "health", "inventory", "blockData"):
            meta.pop(key, None)

        try:
            WorldStore.save(self.currentWorld, meta, self.get_all_edits())
            self.currentWorldMeta = meta
        except OSError as e:
            self.show_message(f"Couldn't save world: {e}")

    def quit_to_title(self):
        self.fire_event("world_left")
        self.save_current_world()

        if self.lan.running:
            self.lan.stop()

        self.clear_remote_players()

        self.inWorld = False
        self.waitingForWorld = False
        self.currentWorld = None
        self.currentWorldMeta = {}
        self.currentWorldName = None

        self.show_title()

    def clear_remote_players(self):
        for node in self.remote_player_nodes.values():
            node.removeNode()

        self.remote_player_nodes.clear()
        self.remote_player_names.clear()
        self.remote_players.clear()

    def on_lan_world_received(self, flat, edits):
        # Called from the network thread; the main loop applies it.
        self.pendingWorldBlocks = (flat, edits)

    def update_title_camera(self, dt):
        self.titleCameraAngle += dt * 4
        angle = math.radians(self.titleCameraAngle)

        self.camera.setPos(math.cos(angle) * 26, math.sin(angle) * 26, 16)
        self.camera.lookAt(0, 0, 2)

    def get_numeric_range(self, key, value):
        if key in SETTING_RANGES:
            return SETTING_RANGES[key]

        value = float(value)

        if value <= 1:
            return 0, 1

        return 0, max(value * 2, 10)

    def open_options_menu(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()

        width, height = 2.2, 1.5
        top = height / 2
        panel = self.make_panel(width, height, "Settings")
        self.menuPanel = panel
        self.menuBack = self.show_main_menu

        self.settingsTab = max(0, min(self.settingsTab, len(SETTINGS_TABS) - 1))
        tab_name, keys = SETTINGS_TABS[self.settingsTab]

        # Tab sidebar.
        y = top - 0.33

        for index, (name, _) in enumerate(SETTINGS_TABS):
            colors = UI_BUTTON_ON if index == self.settingsTab else UI_BUTTON
            self.make_button(panel, name, (-width / 2 + 0.3, y), 0.46, self.select_settings_tab, [index],
                             height=0.1, colors=colors, text_scale=0.042)
            y -= 0.125

        DirectFrame(
            parent=panel,
            frameColor=(1, 1, 1, 0.08),
            frameSize=(-0.003, 0.003, -top + 0.2, top - 0.25),
            relief=DGG.FLAT,
            pos=(-width / 2 + 0.6, 0, 0)
        )

        area = (-width / 2 + 0.66, width / 2 - 0.08)

        if keys == "packs":
            self.build_resource_pack_tab(panel, area, top - 0.3)
        elif keys == "mods":
            self.build_mods_tab(panel, area, top - 0.3)
        else:
            y = top - 0.33

            for index, key in enumerate(keys):
                self.build_setting_row(panel, key, area, y, index)
                y -= 0.17

            if tab_name == "Controls":
                self.build_controls_help(panel, area, y - 0.03)

        bottom = -top + 0.11
        reset_text = {"packs": "Turn Off All Packs", "mods": "Turn Off All Mods"}.get(
            keys if isinstance(keys, str) else None, "Reset to Defaults")
        self.make_button(panel, reset_text, (0.0, bottom), 0.55, self.reset_settings_tab,
                         height=0.1, colors=UI_BUTTON_DANGER, text_scale=0.042)
        self.make_button(panel, "Done", (0.68, bottom), 0.55, self.show_main_menu, height=0.1, text_scale=0.045)

    def select_settings_tab(self, index):
        self.settingsTab = index
        self.open_options_menu()

    def reset_settings_tab(self):
        keys = SETTINGS_TABS[self.settingsTab][1]

        if keys == "packs":
            self.set_active_packs([])
            return

        if keys == "mods":
            self.settings["disabledMods"] = [mod["id"] for mod in self.mods]
            self.save_settings_file()
            self.open_options_menu()
            return

        for key in keys:
            self.apply_setting(key, DEFAULT_SETTINGS[key])

        self.open_options_menu()

    def build_setting_row(self, panel, key, area, y, index):
        left, right = area
        value = self.settings.get(key, DEFAULT_SETTINGS[key])

        if index % 2 == 0:
            DirectFrame(
                parent=panel,
                frameColor=(1, 1, 1, 0.04),
                frameSize=(left - 0.03, right + 0.03, -0.08, 0.08),
                relief=DGG.FLAT,
                pos=(0, 0, y - 0.015)
            )

        self.make_label(panel, OPTION_LABELS.get(key, nice_setting_name(key)), (left, y + 0.005),
                        scale=0.046, align=TextNode.ALeft)
        self.make_label(panel, SETTING_DESCRIPTIONS.get(key, ""), (left, y - 0.05),
                        scale=0.032, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        if isinstance(value, bool):
            colors = UI_BUTTON_ON if value else UI_BUTTON
            self.make_button(panel, "ON" if value else "OFF", (right - 0.18, y - 0.015), 0.36,
                             self.toggle_bool_setting, [key], height=0.09, colors=colors, text_scale=0.045)
            return

        min_value, max_value = self.get_numeric_range(key, value)

        value_label = self.make_label(panel, format_setting_value(key, value), (right, y - 0.03),
                                      scale=0.045, align=TextNode.ARight)

        slider = DirectSlider(
            parent=panel,
            range=(min_value, max_value),
            value=float(value),
            pageSize=(max_value - min_value) / 20,
            scale=0.27,
            pos=(right - 0.48, 0, y - 0.015),
            frameSize=(-1, 1, -0.04, 0.04),
            frameColor=(0.25, 0.28, 0.33, 1),
            relief=DGG.FLAT,
            thumb_frameSize=(-0.06, 0.06, -0.14, 0.14),
            thumb_frameColor=UI_SLIDER_THUMB,
            thumb_relief=DGG.FLAT,
            command=self.change_numeric_setting,
            extraArgs=[key]
        )

        self.optionWidgets[key] = {"slider": slider, "label": value_label}

    def build_controls_help(self, panel, area, y):
        left, right = area
        self.make_label(panel, "Controls", (left, y), scale=0.046, align=TextNode.ALeft)
        y -= 0.09

        per_column = (len(CONTROLS_HELP) + 1) // 2
        column_width = (right - left) / 2

        for index, (key, action) in enumerate(CONTROLS_HELP):
            x = left + (index // per_column) * column_width
            row_y = y - (index % per_column) * 0.075
            self.make_label(panel, key, (x, row_y), scale=0.036, fg=UI_ACCENT, align=TextNode.ALeft)
            self.make_label(panel, action, (x + 0.3, row_y), scale=0.036, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

    def build_resource_pack_tab(self, panel, area, top):
        left, right = area
        self.scan_resource_packs()

        active = self.get_active_pack_ids()
        available = [pack_id for pack_id in self.resourcePacks if pack_id not in active]

        gap = 0.06
        column_width = (right - left - gap) / 2
        list_top = top - 0.09
        list_height = 0.74
        right_x = left + column_width + gap

        self.make_label(panel, "Available - click to turn on", (left, top - 0.03),
                        scale=0.036, fg=UI_TEXT_MUTED, align=TextNode.ALeft)
        self.make_label(panel, "Active - top pack wins", (right_x, top - 0.03),
                        scale=0.036, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        available_list = self.build_pack_list(panel, available, left, list_top, column_width, list_height, False)
        self.build_pack_list(panel, active + [None], right_x, list_top, column_width, list_height, True)

        if not available:
            message = "No other packs found.\nAdd folders or .zip files\nto the pack folder."
            OnscreenText(parent=available_list.getCanvas(), text=message, pos=(column_width / 2, -0.12),
                         scale=0.035, fg=UI_TEXT_MUTED, align=TextNode.ACenter)

        y = list_top - list_height - 0.075
        self.make_button(panel, "Open Pack Folder", (left + column_width / 2, y), column_width,
                         self.open_pack_folder, height=0.09, text_scale=0.04)
        self.make_button(panel, "Reload Packs", (right_x + column_width / 2, y), column_width,
                         self.reload_packs_from_menu, height=0.09, text_scale=0.04)

    def build_pack_list(self, panel, pack_ids, x, top, width, height, active):
        row_height = 0.15
        content_height = max(height, len(pack_ids) * row_height + 0.01)

        frame = DirectScrolledFrame(
            parent=panel,
            pos=(x, 0, top),
            frameSize=(0, width, -height, 0),
            canvasSize=(0, width - 0.05, -content_height, 0),
            frameColor=(0, 0, 0, 0.3),
            relief=DGG.FLAT,
            scrollBarWidth=0.035,
            verticalScroll_relief=DGG.FLAT,
            verticalScroll_frameColor=(0.12, 0.13, 0.16, 1),
            verticalScroll_thumb_relief=DGG.FLAT,
            verticalScroll_thumb_frameColor=UI_SLIDER_THUMB,
            verticalScroll_incButton_relief=None,
            verticalScroll_decButton_relief=None,
            horizontalScroll_relief=None
        )
        frame.horizontalScroll.hide()
        canvas = frame.getCanvas()

        for index, pack_id in enumerate(pack_ids):
            self.build_pack_row(canvas, pack_id, -index * row_height - 0.005,
                                width - 0.06, row_height - 0.01, active)

        return frame

    def build_pack_row(self, parent, pack_id, y, width, height, active):
        if pack_id is None:
            info = {"name": "Default", "description": "Always on, at the bottom", "icon": None}
        else:
            info = self.resourcePacks[pack_id]

        if active:
            row = DirectFrame(parent=parent, frameColor=UI_BUTTON[0], frameSize=(0, width, -height, 0),
                              relief=DGG.FLAT, pos=(0.005, 0, y))
        else:
            row = DirectButton(parent=parent, frameColor=UI_BUTTON, frameSize=(0, width, -height, 0),
                               relief=DGG.FLAT, pos=(0.005, 0, y),
                               command=self.activate_pack, extraArgs=[pack_id])

        icon_size = height - 0.03
        cm = CardMaker("pack-icon")
        cm.setFrame(0.015, 0.015 + icon_size, -height + 0.015, -0.015)
        icon = row.attachNewNode(cm.generate())

        if info["icon"]:
            icon.setTexture(self.load_texture(Filename.fromOsSpecific(info["icon"])))
        else:
            icon.setTexture(self.textures["grass_side"])

        # Leave room for the up/down/remove buttons on active packs.
        name_chars, description_chars = (13, 20) if active and pack_id else (22, 32)
        text_x = icon_size + 0.035

        OnscreenText(parent=row, text=self.shorten(info["name"], name_chars), pos=(text_x, -0.06),
                     scale=0.04, fg=UI_TEXT, shadow=UI_SHADOW, align=TextNode.ALeft)
        OnscreenText(parent=row, text=self.shorten(info["description"], description_chars), pos=(text_x, -0.11),
                     scale=0.03, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        if active and pack_id:
            x = width - 0.045

            for text, command, args in (("x", self.deactivate_pack, [pack_id]),
                                        ("v", self.move_pack, [pack_id, 1]),
                                        ("^", self.move_pack, [pack_id, -1])):
                self.make_button(row, text, (x, -height / 2), 0.065, command, args,
                                 height=0.07, text_scale=0.04)
                x -= 0.075

    def shorten(self, text, length):
        return text if len(text) <= length else text[:length - 3] + "..."

    def set_active_packs(self, pack_ids):
        self.settings["resourcePacks"] = list(pack_ids)
        self.save_settings_file()
        self.reload_resources()
        self.open_options_menu()

    def activate_pack(self, pack_id):
        self.set_active_packs([pack_id] + [p for p in self.get_active_pack_ids() if p != pack_id])

    def deactivate_pack(self, pack_id):
        self.set_active_packs([p for p in self.get_active_pack_ids() if p != pack_id])

    def move_pack(self, pack_id, delta):
        active = self.get_active_pack_ids()
        index = active.index(pack_id)
        new_index = max(0, min(len(active) - 1, index + delta))
        active.insert(new_index, active.pop(index))
        self.set_active_packs(active)

    def reload_packs_from_menu(self):
        self.reload_resources()
        self.show_message("Resource packs reloaded")
        self.open_options_menu()

    def build_mods_tab(self, panel, area, top):
        left, right = area
        width = right - left
        height = 0.74
        row_height = 0.15
        disabled = set(self.settings.get("disabledMods") or [])

        self.make_label(panel, "Changes take effect after restarting the game", (left, top - 0.03),
                        scale=0.036, fg=UI_TEXT_MUTED, align=TextNode.ALeft)

        frame = DirectScrolledFrame(
            parent=panel,
            pos=(left, 0, top - 0.09),
            frameSize=(0, width, -height, 0),
            canvasSize=(0, width - 0.05, -max(height, len(self.mods) * row_height + 0.01), 0),
            frameColor=(0, 0, 0, 0.3),
            relief=DGG.FLAT,
            scrollBarWidth=0.035,
            verticalScroll_relief=DGG.FLAT,
            verticalScroll_frameColor=(0.12, 0.13, 0.16, 1),
            verticalScroll_thumb_relief=DGG.FLAT,
            verticalScroll_thumb_frameColor=UI_SLIDER_THUMB,
            verticalScroll_incButton_relief=None,
            verticalScroll_decButton_relief=None,
            horizontalScroll_relief=None
        )
        frame.horizontalScroll.hide()
        canvas = frame.getCanvas()

        if not self.mods:
            OnscreenText(parent=canvas, text="No mods installed.\nAdd them to the mods folder.",
                         pos=(width / 2, -0.12), scale=0.035, fg=UI_TEXT_MUTED, align=TextNode.ACenter)

        row_width = width - 0.06

        for index, mod in enumerate(self.mods):
            h = row_height - 0.01
            row = DirectFrame(parent=canvas, frameColor=UI_BUTTON[0], frameSize=(0, row_width, -h, 0),
                              relief=DGG.FLAT, pos=(0.005, 0, -index * row_height - 0.005))

            enabled = mod["id"] not in disabled
            loaded = mod["status"] in ("Loaded", "Error")

            if enabled != loaded:
                status, color, detail = "Restart to apply", UI_ACCENT, mod["description"]
            elif mod["status"] == "Error":
                status, color, detail = "Error", (1.0, 0.45, 0.4, 1), mod["error"]
            elif mod["status"] == "Loaded":
                status, color, detail = "Loaded", (0.5, 0.85, 0.5, 1), mod["description"]
            else:
                status, color, detail = "Off", UI_TEXT_MUTED, mod["description"]

            title = mod["name"] + (f"  {mod['version']}" if mod["version"] else "")
            OnscreenText(parent=row, text=self.shorten(title, 34), pos=(0.03, -0.06), scale=0.04,
                         fg=UI_TEXT, shadow=UI_SHADOW, align=TextNode.ALeft)
            OnscreenText(parent=row, text=status, pos=(row_width - 0.27, -0.06), scale=0.034,
                         fg=color, align=TextNode.ARight)
            OnscreenText(parent=row, text=self.shorten(detail, 62), pos=(0.03, -0.11), scale=0.03,
                         fg=UI_TEXT_MUTED, align=TextNode.ALeft)

            self.make_button(row, "ON" if enabled else "OFF", (row_width - 0.13, -h / 2), 0.2,
                             self.toggle_mod, [mod["id"]], height=0.08,
                             colors=UI_BUTTON_ON if enabled else UI_BUTTON, text_scale=0.038)

        self.make_button(panel, "Open Mods Folder", (left + width / 2, top - 0.09 - height - 0.075), 0.6,
                         self.open_folder, [MODS_DIR], height=0.09, text_scale=0.04)

    def toggle_mod(self, mod_id):
        disabled = list(self.settings.get("disabledMods") or [])

        if mod_id in disabled:
            disabled.remove(mod_id)
        else:
            disabled.append(mod_id)

        self.settings["disabledMods"] = disabled
        self.save_settings_file()
        self.open_options_menu()

    def open_pack_folder(self):
        path = os.path.abspath(RESOURCE_PACKS_DIR)

        try:
            os.makedirs(path, exist_ok=True)

            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            self.show_message(f"Could not open folder: {e}")

    def toggle_bool_setting(self, key):
        value = not bool(self.settings.get(key, False))
        self.apply_setting(key, value)
        self.open_options_menu()

    def change_numeric_setting(self, key):
        widget_data = self.optionWidgets.get(key)

        if not widget_data:
            return

        slider = widget_data["slider"]
        label = widget_data["label"]

        value = float(slider["value"])
        old_value = self.settings.get(key)

        if isinstance(old_value, int) and not isinstance(old_value, bool):
            value_to_save = int(round(value))
        else:
            value_to_save = round(value, 3)

        if value_to_save != old_value:
            self.apply_setting(key, value_to_save)

        label["text"] = format_setting_value(key, value_to_save)

    def show_host_screen(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()
        panel = self.make_panel(1.4, 1.3, "Host Game", subtitle="Let other players join this world")
        self.menuPanel = panel
        self.menuBack = self.show_main_menu
        self.hostUpnp = bool(self.settings.get("hostUpnp", True))

        self.make_label(panel, "Port", (-0.55, 0.3), scale=0.042, fg=UI_TEXT_MUTED, align=TextNode.ALeft)
        self.hostPortEntry = self.make_entry(panel, (-0.55, 0.19), str(self.settings.get("hostPort", 40405)), 8)

        self.make_label(panel, "Password (optional)", (-0.55, 0.06), scale=0.042,
                        fg=UI_TEXT_MUTED, align=TextNode.ALeft)
        self.hostPasswordEntry = self.make_entry(panel, (-0.55, -0.05), "", 21, obscured=True, focus=False)

        self.upnpButton = self.make_button(panel, "", (0, -0.2), 1.1, self.toggle_host_upnp, height=0.1,
                                           text_scale=0.042)
        self.update_upnp_button()

        self.make_label(panel, "Internet players need the port forwarded on your router.\n"
                               "Automatic forwarding asks your router to do it (UPnP).",
                        (0, -0.33), scale=0.034, fg=UI_TEXT_MUTED)

        self.make_button(panel, "Start Hosting", (-0.25, -0.53), 0.45, self.start_hosting)
        self.make_button(panel, "Cancel", (0.25, -0.53), 0.45, self.show_main_menu)

    def make_entry(self, parent, pos, text, width, obscured=False, focus=True):
        return DirectEntry(
            parent=parent,
            scale=0.05,
            pos=(pos[0], 0, pos[1]),
            width=width,
            numLines=1,
            focus=1 if focus else 0,
            obscured=1 if obscured else 0,
            initialText=text,
            frameColor=(0.03, 0.04, 0.05, 1),
            relief=DGG.FLAT,
            pad=(0.3, 0.3),
            text_fg=UI_TEXT
        )

    def toggle_host_upnp(self):
        self.hostUpnp = not self.hostUpnp
        self.update_upnp_button()

    def update_upnp_button(self):
        state = "ON" if self.hostUpnp else "OFF"
        self.upnpButton["text"] = f"Automatic Port Forwarding: {state}"
        self.upnpButton["frameColor"] = UI_BUTTON_ON if self.hostUpnp else UI_BUTTON

    def start_hosting(self):
        try:
            port = int(self.hostPortEntry.get().strip())

            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            self.show_message("Port must be a number from 1024 to 65535")
            return

        password = self.hostPasswordEntry.get()
        self.settings["hostPort"] = port
        self.settings["hostUpnp"] = self.hostUpnp
        self.save_settings_file()

        try:
            self.lan.start_host(port, password, self.hostUpnp)
        except OSError as e:
            self.lan.stop()
            self.show_message(f"Couldn't host on port {port}: {e.strerror or e}")
            return

        self.show_message(f"Hosting on port {port}")
        self.show_main_menu()

    def close_lan(self):
        self.lan.stop()
        self.show_message("Stopped hosting")
        self.add_chat_line("[System] Stopped hosting")
        self.show_main_menu()

    def show_available_lan_worlds(self):
        if not self.menuRoot:
            return

        self.clear_menu_panels()
        self.lan.scan_worlds()

        worlds = list(self.lan.available_worlds.values())
        count = len(worlds)
        subtitle = f"Found {count} world{'s' if count != 1 else ''} on your home network"

        panel = self.make_panel(1.6, 1.35, "Multiplayer", subtitle=subtitle)
        self.menuPanel = panel
        self.menuBack = self.show_main_menu

        if not worlds:
            self.make_label(
                panel,
                "No games found on your network.\nUse Direct Connect to join over the internet.",
                (0, 0.12),
                scale=0.045,
                fg=UI_TEXT_MUTED
            )
        else:
            y = 0.26

            for world in worlds[:4]:
                name = world.get("world_name", "ClassiRenderMC World")
                host = world.get("host_username", "Player")
                ip = world.get("ip", "127.0.0.1")
                port = world.get("port", LanManager.GAME_PORT)
                lock = "  [password]" if world.get("password") else ""

                self.make_button(panel, f"{name}  -  {host}  ({ip}:{port}){lock}", (0, y), 1.36,
                                 self.choose_lan_world, [world], height=0.12, text_scale=0.045)
                y -= 0.15

        self.make_button(panel, "Direct Connect...", (-0.5, -0.53), 0.46, self.show_direct_connect)
        self.make_button(panel, "Refresh", (0, -0.53), 0.46, self.show_available_lan_worlds)
        self.make_button(panel, "Back", (0.5, -0.53), 0.46, self.show_main_menu)

    def choose_lan_world(self, world):
        address = f"{world['ip']}:{world['port']}"

        if world.get("password"):
            self.show_direct_connect(address)
        else:
            self.join_lan_world(world["ip"], world["port"])

    def show_direct_connect(self, address=None):
        if not self.menuRoot:
            return

        self.clear_menu_panels()
        panel = self.make_panel(1.4, 1.1, "Direct Connect", subtitle="Join a game over the internet or by IP address")
        self.menuPanel = panel
        self.menuBack = self.show_available_lan_worlds

        self.make_label(panel, "Address: 203.0.113.5:40405, a hostname, or a trycloudflare.com link", (-0.55, 0.2),
                        scale=0.036, fg=UI_TEXT_MUTED, align=TextNode.ALeft)
        self.connectAddressEntry = self.make_entry(
            panel, (-0.55, 0.09), address or str(self.settings.get("lastServerAddress", "")), 21)

        self.make_label(panel, "Password (if the host set one)", (-0.55, -0.04), scale=0.036,
                        fg=UI_TEXT_MUTED, align=TextNode.ALeft)
        self.connectPasswordEntry = self.make_entry(panel, (-0.55, -0.15), "", 21, obscured=True,
                                                    focus=bool(address))

        self.make_button(panel, "Join", (-0.25, -0.4), 0.45, self.submit_direct_connect)
        self.make_button(panel, "Back", (0.25, -0.4), 0.45, self.show_available_lan_worlds)

    def submit_direct_connect(self):
        text = self.connectAddressEntry.get().strip()

        if not text:
            self.show_message("Enter the host's address")
            return

        host, port = text, LanManager.GAME_PORT

        if is_web_address(text):
            port = 0
        elif text.count(":") == 1:
            host, port_text = text.rsplit(":", 1)

            try:
                port = int(port_text)
            except ValueError:
                self.show_message("The port after ':' must be a number")
                return

        self.settings["lastServerAddress"] = text
        self.save_settings_file()
        self.join_lan_world(host.strip(), port, self.connectPasswordEntry.get())

    def on_connection_lost(self, message):
        """Called on the main thread when joining fails or the host goes away."""
        if self.lan.client:
            self.lan.stop()

        if self.inWorld and not self.currentWorld:
            self.quit_to_title()

        self.show_message(message)

    def forget_remote_player(self, username):
        # update_remote_players removes anyone who hasn't been seen for a while.
        if username in self.remote_players:
            self.remote_players[username]["last_seen"] = 0

    def on_exit(self):
        self.save_current_world()
        self.lan.stop(wait=True)

    def join_lan_world(self, ip, port, password=""):
        self.save_current_world()
        self.enter_world({}, False, waiting_for_host=True)
        self.lan.start_client(ip, port, password)

    def raycast(self):
        origin = self.camera.getPos(self.render)
        direction = self.camera.getQuat(self.render).getForward()

        last_empty = None
        distance = 0.0

        while distance <= self.maxRayDistance:
            point = origin + direction * distance
            pos = (math.floor(point.x), math.floor(point.y), math.floor(point.z))

            if pos in self.blocks:
                self.lastRayDistance = distance
                return pos, last_empty

            last_empty = pos
            distance += self.rayStep

        return None, None

    def break_block(self):
        if self.menuOpen or self.chatOpen:
            return

        hit, _ = self.raycast()

        if hit is None:
            return

        old_block = self.blocks.get(hit)
        x, y, z = hit
        self.set_block(x, y, z, BLOCK_AIR)
        self.play_sfx(self.get_break_sound(old_block), rate=random.uniform(0.92, 1.08))
        self.lan.send_block_update(x, y, z, BLOCK_AIR)
        self.fire_event("block_broken", x, y, z, old_block)

    def place_block(self):
        if self.menuOpen or self.chatOpen:
            return

        _, empty = self.raycast()

        if empty is None or empty in self.blocks:
            return

        x, y, z = empty

        if self.block_overlaps_player(x, y, z):
            return

        block_type = self.hotbar[self.hotbarIndex]
        self.set_block(x, y, z, block_type)
        self.play_sfx("place", rate=random.uniform(0.92, 1.08))
        self.lan.send_block_update(x, y, z, block_type)
        self.fire_event("block_placed", x, y, z, block_type)

    def check_collision(self, pos):
        return self.box_collides(pos, self.playerRadius, self.playerHeight)

    def box_collides(self, pos, radius, height):
        for x in range(math.floor(pos.x - radius), math.floor(pos.x + radius) + 1):
            for y in range(math.floor(pos.y - radius), math.floor(pos.y + radius) + 1):
                for z in range(math.floor(pos.z), math.floor(pos.z + height) + 1):
                    if (x, y, z) in self.blocks:
                        return True

        return False

    def move_axis(self, delta):
        old = Vec3(self.playerPos)
        new = self.playerPos + delta

        if not self.check_collision(new):
            self.playerPos = new
        else:
            self.playerPos = old

    def update_mouse(self):
        if self.menuOpen or self.chatOpen:
            return

        if not self.mouseWatcherNode.hasMouse():
            return

        md = self.win.getPointer(0)
        center_x = self.win.getXSize() // 2
        center_y = self.win.getYSize() // 2

        dx = md.getX() - center_x
        dy = md.getY() - center_y

        self.camera.setH(self.camera.getH() - dx * self.mouseSensitivity)
        self.camera.setP(max(-89, min(89, self.camera.getP() - dy * self.mouseSensitivity)))

        self.win.movePointer(0, center_x, center_y)

    def update_movement(self, dt):
        if self.menuOpen or self.chatOpen or self.waitingForWorld:
            return

        if self.chunk_key(self.playerPos.x, self.playerPos.y) not in self.chunkBlocks:
            return

        forward = self.camera.getQuat(self.render).getForward()
        right = self.camera.getQuat(self.render).getRight()

        forward.z = 0
        right.z = 0

        if forward.length() > 0:
            forward.normalize()

        if right.length() > 0:
            right.normalize()

        move = Vec3(0, 0, 0)

        if self.keys.get("w", False):
            move += forward

        if self.keys.get("s", False):
            move -= forward

        if self.keys.get("d", False):
            move += right

        if self.keys.get("a", False):
            move -= right

        if move.length() > 0:
            move.normalize()
            move *= self.playerSpeed * (FLY_SPEED_MULTIPLIER if self.flying else 1) * dt
            before = Vec3(self.playerPos)
            self.move_axis(Vec3(move.x, 0, 0))
            self.move_axis(Vec3(0, move.y, 0))

            if self.onGround and not self.flying:
                self.stepDistance += (self.playerPos - before).length()

                if self.stepDistance >= STEP_DISTANCE:
                    self.stepDistance = 0.0
                    self.play_step_sound()

        if self.flying:
            self.velocityZ = 0.0
            self.onGround = False
            vertical = int(self.keys.get("space", False)) - int(self.keys.get("shift", False))

            if vertical:
                old_z = self.playerPos.z
                self.move_axis(Vec3(0, 0, vertical * FLY_VERTICAL_SPEED * dt))

                # Flying down into the ground lands you.
                if vertical < 0 and self.playerPos.z == old_z:
                    self.flying = False

            return

        if self.keys.get("space", False) and self.onGround:
            self.velocityZ = self.jumpPower
            self.onGround = False

        was_on_ground = self.onGround
        self.velocityZ -= self.gravityStrength * dt
        fall_speed = -self.velocityZ
        old_z = self.playerPos.z
        self.move_axis(Vec3(0, 0, self.velocityZ * dt))

        if self.playerPos.z == old_z and self.velocityZ < 0:
            self.onGround = True
            self.velocityZ = 0
        else:
            self.onGround = False

        if self.onGround and not was_on_ground:
            if fall_speed >= HARD_LANDING_SPEED:
                self.play_sfx("land", rate=random.uniform(0.9, 1.1))
            else:
                self.play_step_sound(0.8)

    def get_spawn_position(self):
        """Spawn point, raised up until the player isn't stuck inside blocks."""
        x, y, z = SPAWN_POS
        column_x, column_y = math.floor(x), math.floor(y)
        tops = [bz for bz in range(self.worldBottomZ, self.worldTopZ + 64)
                if (column_x, column_y, bz) in self.blocks]

        if tops:
            z = max(z, max(tops) + 1)

        pos = Vec3(x, y, z)

        for _ in range(256):
            if not self.check_collision(pos):
                break

            pos.z += 1

        return pos

    def respawn(self, message="You fell out of the world!"):
        self.load_chunks_around(SPAWN_POS[0], SPAWN_POS[1], 1)
        self.playerPos = self.get_spawn_position()
        self.velocityZ = 0.0
        self.onGround = False
        self.flying = False
        self.stepDistance = 0.0
        self.show_message(message)
        self.play_sfx("respawn")

    def update_remote_players(self):
        now = time.time()

        for username in list(self.remote_players.keys()):
            data = self.remote_players[username]

            if now - data.get("last_seen", 0) > 10:
                node = self.remote_player_nodes.pop(username, None)

                if node:
                    node.removeNode()

                self.remote_players.pop(username, None)
                continue

            if username == self.username:
                continue

            pos = data.get("pos", [0, 0, 0])

            if username not in self.remote_player_nodes:
                node = self.render.attachNewNode(f"remote-player-{username}")

                body = self.loader.loadModel("models/box")
                body.reparentTo(node)
                body.setScale(0.35, 0.35, 0.9)
                body.setColor(0.2, 0.45, 1.0, 1)

                name_text = TextNode(f"name-{username}")
                name_text.setText(username)
                name_text.setAlign(TextNode.ACenter)
                name_text.setTextColor(1, 1, 1, 1)

                name_np = node.attachNewNode(name_text)
                name_np.setBillboardPointEye()
                name_np.setScale(0.35)
                name_np.setZ(1.45)

                self.remote_player_nodes[username] = node
                self.remote_player_names[username] = name_np

            node = self.remote_player_nodes[username]
            node.setPos(pos[0], pos[1], pos[2])

    def lan_update_task(self, task):
        self.lan.tick()
        self.update_remote_players()
        self.update_status_text()
        return Task.cont

    def update(self, task):
        dt = min(globalClock.getDt(), self.maxDeltaTime)

        if self.pendingWorldBlocks is not None:
            if self.inWorld:
                flat, edits = self.pendingWorldBlocks
                self.reset_chunks(flat, edits)
                self.load_chunks_around(SPAWN_POS[0], SPAWN_POS[1], 1)
                self.waitingForWorld = False
                self.playerPos = self.get_spawn_position()

            self.pendingWorldBlocks = None

        self.apply_pending_block_updates()

        while self.pendingModEvents:
            name, args = self.pendingModEvents.popleft()
            self.fire_event(name, *args)

        if self.inWorld:
            self.update_chunks(self.playerPos.x, self.playerPos.y)
        else:
            self.update_chunks(0, 0)

        self.play_pending_sfx()

        if self.inWorld:
            self.update_mouse()
            self.update_movement(dt)

            if self.playerPos.z < self.voidZ:
                self.respawn()

            limit = WORLD_BORDER - self.playerRadius
            self.playerPos.x = max(-limit, min(limit, self.playerPos.x))
            self.playerPos.y = max(-limit, min(limit, self.playerPos.y))

            self.fire_event("tick", dt)

            self.camera.setPos(self.playerPos.x, self.playerPos.y, self.playerPos.z + self.playerHeight)

            self.update_hover_overlay()

            self.autosaveTimer -= dt

            if self.autosaveTimer <= 0:
                self.autosaveTimer = AUTOSAVE_SECONDS
                self.save_current_world()
        else:
            self.update_title_camera(dt)

        if self.hotbarNameTimer > 0:
            self.hotbarNameTimer -= dt

            if self.hotbarNameTimer <= 0:
                self.hotbarName.setText("")

        if self.messageTimer > 0:
            self.messageTimer -= dt

            if self.messageTimer <= 0:
                self.messageBox.hide()

        if self.chatVisibleTimer > 0 and not self.chatOpen:
            self.chatVisibleTimer -= dt

            if self.chatVisibleTimer <= 0:
                self.update_chat_text()

        if self.showFps:
            fps = globalClock.getAverageFrameRate()
            self.fpsText.setText(f"FPS: {fps:.0f}")

        return Task.cont

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", default="Player")
    return parser.parse_args()


def main():
    args = parse_args()
    game = ClassiRenderMC(username=args.username)
    game.run()


if __name__ == "__main__":
    main()
