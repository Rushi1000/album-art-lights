"""
Album Art Lights — sync smart lights to Spotify album art in real time.

An AppDaemon app for Home Assistant. Splits the currently playing album cover
into quadrants, extracts the dominant vibrant color from each, and pushes those
colors to a set of lights — one light per quadrant — so a room's lighting
mirrors the artwork of whatever is playing.

One module, many rooms: every setting comes from apps.yaml, so a second (or
third) room is just another entry in the config with different light entities.

Repo: https://github.com/YOUR_USERNAME/album-art-lights
License: MIT
"""

import threading
from collections import Counter
from io import BytesIO

import appdaemon.plugins.hass.hassapi as hass
import requests
from PIL import Image, ImageFilter

# Quadrant keys, in the order lights are assigned from config.
QUADRANTS = ("top_left", "top_right", "bottom_left", "bottom_right")

# Tuning defaults — all overridable from apps.yaml.
DEFAULTS = {
    "poll_interval": 1,          # seconds between Spotify state checks
    "image_size": 50,            # album art is downscaled to NxN before analysis
    "blur_radius": 12,           # gaussian blur; blends colors across quadrants
    "quantize": 10,              # RGB rounding step when counting colors
    "min_brightness": 10,        # ignore near-black pixels (sum of R+G+B)
    "max_brightness": 700,       # ignore blown-out white pixels
    "min_saturation": 10,        # ignore grey pixels when hunting for color
    "dark_pixel_threshold": 50,  # a pixel this dim counts as "dark"
    "dark_quadrant_ratio": 0.75, # this share of dark pixels -> light turns off
    "white_saturation_max": 30,  # below this, use color temp instead of RGB
    "warm_kelvin": 3000,
    "cool_kelvin": 4000,
    "idle_kelvin": 4000,
    "brightness": 255,
    "transition": 0,             # 0 = instant, no fade
    "request_timeout": 10,
}


class AlbumArtLights(hass.Hass):
    # ------------------------------------------------------------------ setup

    def initialize(self):
        self.media_player = self.args.get("media_player", "media_player.spotify")
        self.toggle = self.args.get("toggle")
        self.room = self.args.get("room", "Album Art Lights")

        lights = self.args.get("lights", [])
        if len(lights) != 4:
            self.log(
                f"[{self.room}] ERROR: expected 4 light entities, got {len(lights)}. "
                "Provide lights in order: top_left, top_right, bottom_left, bottom_right."
            )
            return
        self.light_map = dict(zip(lights, QUADRANTS))

        self.cfg = {**DEFAULTS, **{k: v for k, v in self.args.items() if k in DEFAULTS}}
        self.ha_url = self.args.get("ha_url", "http://homeassistant.local:8123")
        self.ha_token = self.args.get("ha_token", "")

        self.last_pic = None

        self.listen_state(self.media_changed, self.media_player, attribute="entity_picture")
        self.listen_state(self.state_changed, self.media_player)
        if self.toggle:
            self.listen_state(self.toggle_changed, self.toggle)

        self.run_every(self.poll_media_player, "now", self.cfg["poll_interval"])
        self.log(f"[{self.room}] Album Art Lights started — {len(self.light_map)} lights")

    def is_active(self):
        """Enabled when no toggle is configured, or the configured toggle is on."""
        return self.toggle is None or self.get_state(self.toggle) == "on"

    # --------------------------------------------------------------- triggers

    def toggle_changed(self, entity, attribute, old, new, kwargs):
        if new == "on":
            self.log(f"[{self.room}] Activated")
            self.sync_now(force=True)
        elif new == "off":
            self.log(f"[{self.room}] Deactivated — returning to white")
            self.set_idle_white()

    def state_changed(self, entity, attribute, old, new, kwargs):
        if not self.is_active():
            return
        if new in ("paused", "idle", "off") and old == "playing":
            self.log(f"[{self.room}] Playback {new} — returning to white")
            self.set_idle_white()

    def media_changed(self, entity, attribute, old, new, kwargs):
        if not self.is_active() or new is None or new == old:
            return
        self.last_pic = new
        self.apply_artwork(new)

    def poll_media_player(self, kwargs):
        """Poll because Spotify's HA integration updates lazily on its own."""
        self.call_service("homeassistant/update_entity", entity_id=self.media_player)
        if not self.is_active():
            return
        self.sync_now()

    def sync_now(self, force=False):
        if self.get_state(self.media_player) != "playing":
            return
        pic = self.get_state(self.media_player, attribute="entity_picture")
        if pic and (force or pic != self.last_pic):
            self.last_pic = pic
            self.apply_artwork(pic)

    def apply_artwork(self, image_url):
        colors = self.get_quadrant_colors(image_url)
        if colors:
            self.set_lights(colors)

    # ------------------------------------------------------- color extraction

    def get_quadrant_colors(self, image_url):
        """Download the album art and return {quadrant: (r,g,b) or None}."""
        try:
            if image_url.startswith("http"):
                url, headers = image_url, {}
            else:
                url = f"{self.ha_url}{image_url}"
                headers = {"Authorization": f"Bearer {self.ha_token}"}

            response = requests.get(url, headers=headers, timeout=self.cfg["request_timeout"])
            response.raise_for_status()

            size = self.cfg["image_size"]
            img = Image.open(BytesIO(response.content)).resize((size, size)).convert("RGB")
            # Blur first: colors bleed across quadrant borders, so adjacent
            # lights blend into each other instead of hard-switching.
            img = img.filter(ImageFilter.GaussianBlur(radius=self.cfg["blur_radius"]))

            mid = size // 2
            regions = {
                "top_left": (0, 0, mid, mid),
                "top_right": (mid, 0, size, mid),
                "bottom_left": (0, mid, mid, size),
                "bottom_right": (mid, mid, size, size),
            }
            return {
                name: self.dominant_color(list(img.crop(box).getdata()))
                for name, box in regions.items()
            }
        except Exception as e:
            self.log(f"[{self.room}] Error extracting colors: {e}")
            return None

    def dominant_color(self, pixels):
        """Most representative vibrant color in a pixel list.

        Returns None when the region is mostly dark — the caller reads that as
        "this light should be off" rather than inventing a color from noise.
        """
        if not pixels:
            return None

        dark = sum(1 for r, g, b in pixels if r + g + b < self.cfg["dark_pixel_threshold"])
        if dark > len(pixels) * self.cfg["dark_quadrant_ratio"]:
            return None

        q = self.cfg["quantize"]
        vibrant = []
        for r, g, b in pixels:
            brightness = r + g + b
            if brightness < self.cfg["min_brightness"] or brightness > self.cfg["max_brightness"]:
                continue
            if max(r, g, b) - min(r, g, b) < self.cfg["min_saturation"]:
                continue
            vibrant.append((r // q * q, g // q * q, b // q * q))

        if vibrant:
            # Of the most common colors, prefer the most saturated one, weighted
            # by how much of the quadrant it covers.
            top = Counter(vibrant).most_common(5)
            best = max(top, key=lambda item: (max(item[0]) - min(item[0])) * item[1])
            return best[0]

        # No vibrant pixels: fall back to the most common non-black color so
        # muted artwork still lights up rather than going dark.
        fallback = [
            (r // q * q, g // q * q, b // q * q)
            for r, g, b in pixels
            if r + g + b > self.cfg["min_brightness"]
        ]
        if fallback:
            return Counter(fallback).most_common(1)[0][0]
        return None

    # ---------------------------------------------------------- light control

    def set_lights(self, colors):
        def apply(light, quadrant):
            color = colors.get(quadrant)
            try:
                if color is None:
                    self.log(f"[{self.room}] {light} off — {quadrant} is dark")
                    self.call_service("light/turn_off", entity_id=light)
                    return

                r, g, b = color
                if max(r, g, b) - min(r, g, b) < self.cfg["white_saturation_max"]:
                    # Near-grey: real color temperature looks far better on
                    # smart bulbs than sending equal RGB values.
                    avg = (r + g + b) / 3
                    kelvin = self.cfg["cool_kelvin"] if avg > 180 else self.cfg["warm_kelvin"]
                    brightness = max(40, min(255, int(avg)))
                    self.log(f"[{self.room}] {light} white {kelvin}K @ {brightness}")
                    self.call_service(
                        "light/turn_on",
                        entity_id=light,
                        color_temp_kelvin=kelvin,
                        brightness=brightness,
                        transition=self.cfg["transition"],
                    )
                else:
                    self.log(f"[{self.room}] {light} RGB({r}, {g}, {b})")
                    self.call_service(
                        "light/turn_on",
                        entity_id=light,
                        rgb_color=[r, g, b],
                        brightness=self.cfg["brightness"],
                        transition=self.cfg["transition"],
                    )
            except Exception as e:
                self.log(f"[{self.room}] Error setting {light}: {e}")

        self.run_parallel(apply, self.light_map.items())

    def set_idle_white(self):
        def apply(light, _quadrant):
            try:
                self.call_service(
                    "light/turn_on",
                    entity_id=light,
                    color_temp_kelvin=self.cfg["idle_kelvin"],
                    brightness=self.cfg["brightness"],
                    transition=self.cfg["transition"],
                )
            except Exception as e:
                self.log(f"[{self.room}] Error setting {light} to white: {e}")

        self.run_parallel(apply, self.light_map.items())

    @staticmethod
    def run_parallel(fn, items):
        """Fire every light command at once — serial calls make the room
        change color in a visible wave instead of all at the same instant."""
        threads = [threading.Thread(target=fn, args=(a, b)) for a, b in items]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
