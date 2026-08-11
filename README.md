# Album Art Lights

Sync smart lights to Spotify album art in real time.

Four ceiling lights, one album cover. The cover gets split into quadrants, the
dominant color of each quadrant is extracted, and each light takes the color of
its matching corner — so the room's lighting becomes an ambient, blurred
projection of whatever is playing. Change the song, and the whole room changes
with it in about a second.

Built as an [AppDaemon](https://appdaemon.readthedocs.io/) app for
[Home Assistant](https://www.home-assistant.io/). Runs on my homelab against
Tuya recessed lights, but works with any light Home Assistant can set an
`rgb_color` on.

![Album art lights in action](docs/demo.jpg)
<!-- Replace docs/demo.jpg with your own photo -->

## How it works

```
Spotify (HA media_player)
        │  entity_picture changes
        ▼
  download album art ──► resize to 50×50 ──► gaussian blur
        │
        ▼
  split into 4 quadrants
        │
        ▼
  per quadrant: find dominant vibrant color
        │
        ▼
  4 light commands, fired in parallel threads
```

A few decisions that mattered more than expected:

**Blur before splitting.** Without it, the four lights hard-switch between
unrelated colors and it reads as noise. A heavy gaussian blur (radius 12 on a
50×50 image) makes colors bleed across the quadrant borders, so adjacent lights
blend into each other — much closer to the gradient look Apple Music uses
behind its now-playing screen.

**Dark quadrants turn the light off.** Very dark covers (think Don Toliver's
*OCTANE*) have quadrants that are essentially black. Picking the "most colorful"
pixel there surfaces compression artifacts and lands on a random purple. So if
more than 75% of a quadrant's pixels are near-black, that light just turns off,
which looks intentional instead of broken.

**Grey uses color temperature, not RGB.** Sending `rgb_color: [200, 200, 200]`
to a smart bulb produces a slightly sickly off-white. Detecting low saturation
and switching to `color_temp_kelvin` instead gets you real, clean white — warm
for dim greys, cool for bright ones.

**Parallel light commands.** Called serially, the four lights change in a
visible wave. Each command goes out on its own thread so the room shifts all at
once, and `transition: 0` removes the fade.

**1-second polling.** Spotify's Home Assistant integration updates lazily on
its own schedule, so the app force-refreshes the entity every second. That
tracks song changes closely enough that the lights move with the music instead
of lagging behind it.

## Requirements

- Home Assistant with the [Spotify integration](https://www.home-assistant.io/integrations/spotify/) configured
- The AppDaemon add-on
- 4 color-capable lights per room, exposed to Home Assistant
- `Pillow` and `requests` (add them to AppDaemon's Python packages)

## Install

**1. Add the Python dependencies.** In the AppDaemon add-on configuration:

```yaml
python_packages:
  - pillow
  - requests
```

**2. Copy the app.** Drop `apps/album_art_lights.py` into your AppDaemon
`apps/` directory.

**3. Create a toggle** (optional but recommended) in Home Assistant —
*Settings → Devices & Services → Helpers → Create helper → Toggle*. This lets
you turn the effect on and off from a dashboard or automation.

**4. Configure it** in `apps.yaml` — see `apps.yaml.example`:

```yaml
theater_album_lights:
  module: album_art_lights
  class: AlbumArtLights
  room: Theater
  media_player: media_player.spotify
  toggle: input_boolean.album_art_lights
  lights:
    - light.theater_lights_3   # top left
    - light.theater_lights_4   # top right
    - light.theater_lights_1   # bottom left
    - light.theater_lights_2   # bottom right
  ha_url: http://YOUR_HA_IP:8123
  ha_token: YOUR_LONG_LIVED_ACCESS_TOKEN
```

**5. Restart AppDaemon.** The log should show
`[Theater] Album Art Lights started — 4 lights`.

> **Light order matters.** The four entities map to quadrants in order:
> top-left, top-right, bottom-left, bottom-right. Get them physically backwards
> and the effect still works, it just won't match the cover's layout.

## Multiple rooms

The module is config-driven, so a second room is another block in `apps.yaml`
with its own lights and toggle — no code duplication:

```yaml
bedroom_album_lights:
  module: album_art_lights
  class: AlbumArtLights
  room: Bedroom
  toggle: input_boolean.bedroom_album_art_lights
  lights:
    - light.bedroom_light_1
    - light.bedroom_light_2
    - light.bedroom_light_3
    - light.bedroom_light_4
  ha_url: http://YOUR_HA_IP:8123
  ha_token: YOUR_LONG_LIVED_ACCESS_TOKEN
```

Both rooms follow the same Spotify account, so the whole house can match the
same song.

## Configuration reference

| Key | Default | What it does |
|---|---|---|
| `media_player` | `media_player.spotify` | Media player entity to follow |
| `toggle` | *(none)* | `input_boolean` that enables the effect; always on if omitted |
| `lights` | *(required)* | Exactly 4 light entities: TL, TR, BL, BR |
| `room` | `Album Art Lights` | Label used in log lines |
| `ha_url` | `http://homeassistant.local:8123` | Base URL for fetching artwork |
| `ha_token` | `""` | Long-lived access token (only needed for local artwork URLs) |
| `poll_interval` | `1` | Seconds between Spotify state checks |
| `image_size` | `50` | Album art is downscaled to this many pixels square |
| `blur_radius` | `12` | Gaussian blur radius; higher = more color blending |
| `dark_quadrant_ratio` | `0.75` | Share of near-black pixels before a light turns off |
| `white_saturation_max` | `30` | Below this saturation, use color temp instead of RGB |
| `warm_kelvin` / `cool_kelvin` | `3000` / `4000` | Color temps used for greys |
| `idle_kelvin` | `4000` | Color temp when paused or disabled |
| `brightness` | `255` | Brightness for color output |
| `transition` | `0` | Fade time in seconds; 0 is instant |

## Tuning notes

- **Colors feel too washed out?** Lower `blur_radius` toward 6–8 for more
  distinct per-quadrant colors.
- **Too many lights turning off?** Raise `dark_quadrant_ratio` toward 0.85.
- **Whites look tinted?** Raise `white_saturation_max` so more near-greys get
  routed through color temperature.
- **Lights feel sluggish?** Confirm the bulbs support `transition`; some ignore
  it and apply their own fade in firmware.

## License

MIT — see [LICENSE](LICENSE).
