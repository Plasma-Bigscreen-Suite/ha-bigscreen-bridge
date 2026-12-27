# Couchloom Bridge for Home Assistant

> **Independent project:** Couchloom Bridge for Home Assistant is part of the [Couchloom](https://github.com/Plasma-Bigscreen-Suite), an unofficial, independent project for Linux television setups. It is not affiliated with or endorsed by KDE. Existing repository, release, package, command and service identifiers remain unchanged during the naming transition.

A Home Assistant integration for a TV running KDE Plasma Bigscreen. It talks to the
Bigscreen Bridge service on the TV over an authenticated local WebSocket and gives
you native media players for the TV and its apps.

This repository holds only the Home Assistant side, packaged for
[HACS](https://hacs.xyz). The bridge service that runs on the TV, and the patches
for the four supported apps, live in the separate [bigscreen-bridge](https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge) repository. Without
the bridge running on the TV this integration has nothing to connect to.

## What you get

- One media player for the TV: source selection between apps, system volume and
  mute, display on and off, media browsing, `play_media` with typed IDs.
- One media player each for Stremio TV, Flimmer and YouTube (VacuumTube) when the
  app is installed: title, artwork, position, duration, and only the transport
  controls the app reports.
- Media browsing for Flimmer channels, the Music Assistant library shown in
  Couchside, and Stremio's stored library.
- Couchside has no player of its own: Music Assistant owns its playback. While
  Couchside is the active app, the TV player passes play, pause, stop, next,
  previous and seek to the Music Assistant player for this TV, and shows its title,
  artist, album, artwork and position. Picking a track, album, artist or playlist
  plays it through Music Assistant and opens Couchside's Now Playing. This needs the
  [Music Assistant integration](https://www.home-assistant.io/integrations/music_assistant/);
  without it, Couchside is navigation only. The TV player's volume stays the TV's
  system volume.

## Bridge status and LED lights

The TV device also gets these entities.

**Under Diagnostic:**
- **Bridge version**, **Bridge started**, **Bridge health**
- **Connected clients**, **Discovery**, **MQTT**
- **Display**, **Volume**, **Focused app**
- **Windows**, **Warnings** (with the latest message)

The bridge's status is polled every 30 s, while the display, volume and focused app
update as soon as the bridge pushes them. **Download diagnostics** returns the
bridge's full report, without the token.

**When LedFx or HyperHDR runs on the TV** (bridge 0.2.0 or later):
- **LedFx:**
  - a light per virtual: on/off, brightness, RGB colour, and its effects;
  - a **LedFx** switch: playing or paused;
  - a scene per LedFx scene;
  - **LedFx service** and **LedFx devices online**.
- **HyperHDR:**
  - a light per instance: on means running; RGB colour and effects override the
    video, and the effect **Video** returns to it; brightness is the output scale;
  - **HyperHDR service**, **HyperHDR output** and **HyperHDR grabber** (with the last
    error).

New LedFx virtuals, scenes or HyperHDR instances appear after reloading the
integration.

## Bridge updates

A bridge that reports its updater (the `update` key in its state) gets an update
entity, **Bridge**, shown under Settings → Updates like any other update:

- **Install** asks the bridge for `update_install`: it starts its own updater
  (`bigscreen-bridge-update.service`) with the newest release on its channel. This
  happens even while something plays, which stops for about a minute while the bridge
  restarts. A chosen version is not offered.
- **Check for updates** asks the bridge for `update_check` (answered from its cache
  when asked twice within a minute). A failed check is one warning in the log and is
  shown in the release summary.
- While the updater runs, the entity shows the update in progress. The last failed
  update or check is in the release summary, and the release notes link to GitHub.

An older bridge has no such key: then there is no entity and nothing is sent. The
entity appears when an updated bridge connects.

## Glance, Ambient and Assist

These need a bridge that reports `components` in its state (bigscreen-bridge with
component support) and the components themselves on the TV: Glance (overlays and
experiences), Ambient (the screensaver) and Assist (the voice assistant). They were
tested with Home Assistant 2026.11.2 against the real bridge, with stand-in
components on a private session bus; they have not yet run on a TV with the real
components.

### Actions

Every action targets one or more Bigscreen TVs by device, entity or area. With no
target and exactly one TV set up, that TV is used. Floors and labels are not
accepted as targets.

| Action | What it does |
| --- | --- |
| `bigscreen_bridge.show_overlay` | Shows a camera, image, video, notification or sensor values |
| `bigscreen_bridge.open_experience` | Opens `camera`, `cameras`, `tv-controls`, `image`, `video` or `dashboard` |
| `bigscreen_bridge.expand_overlay`, `minimize_overlay`, `dismiss_overlay` | Acts on the overlay on screen, the one named by `overlay_id`, or the one shown with a `key` |
| `bigscreen_bridge.start_ambient`, `stop_ambient`, `configure_ambient` | Starts, stops or changes Ambient |
| `bigscreen_bridge.activate_assistant` | Starts listening, as if the wake word was said; with `mode: hold`, listens until `finish_assistant` |
| `bigscreen_bridge.toggle_assistant`, `finish_assistant`, `cancel_assistant` | Starts or stops the assistant, ends a held turn, or stops it |
| `bigscreen_bridge.launch_application` | Opens Couchside, Stremio TV, Flimmer or VacuumTube |

The fields, their limits and examples are shown in **Developer tools → Actions**. An
action the TV cannot do now (the component is not running, or does not offer it)
fails with a message saying so.

```yaml
action: bigscreen_bridge.show_overlay
data:
  camera_entity: camera.front_door
  title: Front door
  duration: 30
  priority: 80
  key: doorbell
```

### Show a camera on the television

1. **Configure** the integration (Settings → Devices & services → Bigscreen Bridge →
   Configure):
   - **Home Assistant address for the television**: the address the TV uses to reach Home
     Assistant, for example `http://homeassistant.local:8123`. Empty uses Home Assistant's
     internal URL.
   - **Cameras the television may request**: pick the cameras to offer. Empty offers every
     camera.
2. On the TV's device page (or a dashboard) use the select **Camera on screen**. Its options are
   **None** and the cameras by name; the attribute `cameras` maps each name to its entity id.
   Choosing a camera shows it in the corner with the TV's defaults (Glance Settings →
   Overlays) for 30 seconds, or as long as the option **Camera on screen duration** says (0: until
   it is dismissed). **Expand camera** makes it fullscreen, **Dismiss camera** (or **None**)
   closes it. The select follows what the TV shows, so it returns to **None** when the overlay
   closes or times out, and shows a camera an automation put up.
3. The first time, the TV refuses the camera because it does not trust Home Assistant's address
   yet. The select stays at **None** and Home Assistant says "The television does not trust
   http://homeassistant.local:8123 yet. On the television open Glance Settings → Sources and
   allow it." The TV shows "Camera blocked" for a moment.
4. On the TV open **Glance Settings**, go to **Sources** and press OK on **Allow Home Assistant
   at http://homeassistant.local:8123**. **Cancel** is selected: press Down to **Allow**, then
   OK. Choose the camera again in Home Assistant.

The select is there only when the TV's Glance can show cameras. For a doorbell, any automation
can choose the option, or call the action with more control:

```yaml
automation:
  - alias: Doorbell on the TV
    triggers:
      - trigger: state
        entity_id: binary_sensor.doorbell
        to: "on"
    actions:
      - action: select.select_option
        target:
          entity_id: select.living_room_tv_camera_on_screen
        data:
          option: Front door
      # or, with its own position, time and priority:
      # - action: bigscreen_bridge.show_overlay
      #   data: {camera_entity: camera.front_door, duration: 60, priority: 80, key: doorbell}
```

### A doorbell camera that stays while someone is at the door

`show_overlay` closes an overlay after `duration` seconds, 30 when it is not given; `duration: 0`
keeps it until it is dismissed: by the person on the couch (Back on the remote while it is
expanded, or **Dismiss camera**), or by `dismiss_overlay`. Give the overlay a `key` and dismiss it
by that key, so the automation only ever closes its own overlay, never another camera or a
notification that is on screen meanwhile. A dismiss by key of an overlay that is gone already does
nothing. A second `show_overlay` with the same key changes the overlay in place, so a second ring
or person does not stack a second camera. The automation below shows the camera when a person is
seen or the doorbell rings, keeps it while the person is seen, and closes it 30 seconds after
nobody is seen (2 minutes after a ring with nobody seen). Once the person on the couch has closed
it, it comes back only with the next person or ring.

```yaml
automation:
  - alias: Front door camera on the TV while someone is there
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.front_door_person  # person detected
        to: "on"
        id: arrived
      - trigger: state
        entity_id: binary_sensor.doorbell  # the doorbell button
        to: "on"
        id: arrived
      - trigger: state
        entity_id: binary_sensor.front_door_person
        to: "off"
        for: "00:00:30"  # nobody seen for 30 seconds
        id: left
      - trigger: state
        entity_id: binary_sensor.doorbell
        to: "off"
        for: "00:02:00"  # a ring with nobody seen
        id: left
    actions:
      - choose:
          - conditions:
              - condition: trigger
                id: arrived
            sequence:
              - action: bigscreen_bridge.show_overlay
                data:
                  camera_entity: camera.front_door
                  title: Front door
                  priority: 80
                  duration: 0  # until dismissed
                  key: front_door
          - conditions:
              - condition: trigger
                id: left
              - condition: state
                entity_id: binary_sensor.front_door_person
                state: "off"
            sequence:
              - action: bigscreen_bridge.dismiss_overlay
                data:
                  key: front_door
```

To know what the person on the couch did with it, trigger on the events (see Events below):

```yaml
automation:
  - alias: Front door camera closed on the TV
    triggers:
      - trigger: event
        event_type: bigscreen_bridge_event
        event_data:
          type: overlay_dismissed
          key: front_door
          reason: user  # closed on the TV; timeout, command, locked, error ... otherwise
    actions:
      - action: notify.notify
        data:
          message: Someone on the couch closed the front door camera
  - alias: Front door camera expanded on the TV
    triggers:
      - trigger: event
        event_type: bigscreen_bridge_event
        event_data:
          type: overlay_expanded
          key: front_door
    actions:
      - action: light.turn_on
        target:
          entity_id: light.porch
```

A dismiss or expand by key, and the `key` and `reason` of these events, need a bridge that lists
`overlay_lifecycle` in its state's `features`; why an overlay closed needs a Glance that reports it (`overlay_events` in Glance's
`features`), otherwise `reason` is `unknown`. With an older bridge the integration dismisses by key
itself, for the overlay on screen, and the events have no `key` or `reason` (match on
`overlay_id` from `overlay_shown` instead). Tested against the integration's stand-in bridge and,
for the entities, the bridge's own tests; not yet on a TV with a real camera.

This was tested against the real bridge with a stand-in Glance, and Glance's settings window on
its own; not yet with a real camera on a TV.

### Cameras and the two options

Glance holds no Home Assistant token. For a camera, Home Assistant sends the TV the
camera's HLS stream when it has one, then a signed MJPEG stream and a signed
snapshot, signed as Home Assistant's read-only content user. The links last for the
overlay's duration plus a minute, at most an hour; Glance asks for new ones when they
run out.

Three options, under **Configure** -> **Cameras and address** on the integration:
- **Home Assistant address for the television**: the address the TV uses to reach
  Home Assistant, for example `http://homeassistant.local:8123`. Empty uses Home
  Assistant's internal URL.
- **Cameras the television may request**: the cameras **Camera on screen** offers
  (empty: every camera), and those a program on the TV may show without an automation
  having sent them first. Other requests from the TV are refused.
- **Camera on screen duration**: seconds a camera chosen in **Camera on screen** stays; 0 keeps
  it until it is dismissed. Empty uses the TV's default (30 seconds).

Glance only loads addresses whose origin is in its `trusted_origins` setting, so the
Home Assistant address above has to be allowed there once (see above), as well as the
origin of any image, video or dashboard URL you send. An action refused for this
reason fails with "The television does not trust <origin> yet".

### Entities

Added to the TV device when its component first appears, and unavailable while it is
not running:
- **Glance:** **Glance overlay** (on while something is shown), **Overlay on screen** (`none`,
  `passive`, `interactive` or `fullscreen`; attributes `overlay_id`, `key`, `content_type`,
  `camera`, `experience`, `expandable`, `expires_at` (empty: until dismissed), `queued`, and with
  a Glance that reports it, why the last overlay closed: `last_dismissed_key`,
  `last_dismissed_content_type`, `last_dismissed_camera`, `last_dismissed_reason`,
  `last_dismissed_at`), **Glance experience**, select **Camera on screen** (when Glance can show
  cameras), buttons **Expand overlay**, **Minimize overlay** and **Dismiss overlay** (whatever is
  on screen), and **Dismiss camera** and **Expand camera** (available only while a camera is on
  screen, and for expand, while it is in the corner and may be expanded). These read the TV's
  state, so they are right again after a reconnect or a restart, and unavailable while the
  bridge is offline.
- **Ambient:** **Ambient running**, switch **Ambient when idle**, selects **Ambient
  source**, **Ambient collection** and **Ambient style**, buttons **Start Ambient**,
  **Stop Ambient** and **Next Ambient picture**. Under Configuration (Ambient 0.5 or
  later): selects **Ambient picture quality**, **Ambient pictures to show** (all, or
panoramas only; the Ambient release after 0.5.0) and **Ambient burn-in protection**, and,
  disabled until you enable them, **Ambient clock position**, **Ambient text colour** and
  the number **Ambient move clock every** (1 to 60 minutes; the protection level sets all
  three). Under Diagnostic, disabled by default: **Ambient pictures shown**, the cached
  pictures sharp enough for the picture quality, with the total, too small, size unknown and
  not panoramas as attributes. **Ambient style** offers **Pan panoramas only** when Ambient
  has it (it then also reports the pictures to show). With the Ambient release after 0.5.0:
  select **Ambient scenery** (Photos, or Moving footage streamed to the television; under
  Configuration) and, under Diagnostic and disabled by default, **Ambient footage**: the
  scene of moving footage on screen (unknown while photos show), with `available` and the
  scenes kept `offline` as attributes. `configure_ambient` takes `scenery` too; an older
  Ambient refuses it with an error.
- **Assist:** **Assistant** (idle, listening, processing and so on; the attribute `mode`
  is `listen` or `hold` during a turn), switch **Wake word**, select **Wake word mode**,
  buttons **Activate assistant** and **Stop assistant**, and, disabled by default, **Start
  or stop assistant** (Assist 0.5 or later), for a physical switch.
- An event entity per component: **Glance**, **Ambient** and **Assistant**.

With an older Ambient or Assist, which does not report a setting or lacks a command, its
entity is unavailable. Assist's microphone choice and longest hold (`max_hold`) are set on
the television (Assist Settings): Assist offers them to programs on the television only.
Its `prepare` command is not offered: it opens the microphone ahead of a remote's button
press and is of no use from Home Assistant.

A held turn from Home Assistant, for example from a push button that reports press and
release:

```yaml
- action: bigscreen_bridge.activate_assistant
  data:
    mode: hold
# ... when the button is let go:
- action: bigscreen_bridge.finish_assistant
```

### Events

Each event from the TV is also fired on Home Assistant's event bus as
`bigscreen_bridge_event`, with `bridge_id`, `type`, `at` and the event's fields:

| `type` | Fields |
| --- | --- |
| `component_available`, `component_unavailable` | `component` |
| `overlay_shown` | `overlay_id`, `key`, `content_type`, `presentation`, `priority`; with `overlay_lifecycle` also `camera`, `experience`, `expires_at` |
| `overlay_expanded`, `overlay_minimized` | `overlay_id`, `presentation`; with `overlay_lifecycle` also `key`, `content_type`, `camera`, `experience` |
| `overlay_updated` | a show with the same `key` changed the overlay in place; the fields of `overlay_expanded` (`overlay_lifecycle`) |
| `overlay_hidden` | a higher priority overlay took the screen, this one waits; those fields and `reason: preempted` (`overlay_lifecycle`) |
| `overlay_dismissed` | `overlay_id`; with `overlay_lifecycle` also `key`, `content_type`, `presentation`, `camera`, `experience` and `reason`: `timeout`, `user` (a person on the TV: remote, voice), `command` (Home Assistant), `locked`, `error` (the camera stopped), `unavailable` (Glance stopped) or `unknown` |
| `experience_opened`, `experience_closed` | `experience` |
| `ambient_started` | `source`, `collection` |
| `ambient_stopped` | none |
| `assist_activated` | none |
| `assist_completed` | `outcome`: `done`, `cancelled` or `error` |
| `timer_started`, `timer_updated`, `timer_cancelled`, `timer_finished` | `timer_id`, `seconds_left`, `total_seconds`, `active` (see Voice timers) |

Events carry ids, types and numbers only, never titles, URLs or anything said (a timer's
name is not in its event).

```yaml
triggers:
  - trigger: event
    event_type: bigscreen_bridge_event
    event_data:
      type: overlay_dismissed
```

### Voice timers

Home Assistant sets a timer by voice only for a device that handles timers. The TV's
device does, while its entry is loaded: "set a timer for 5 minutes" said to the TV starts
a timer of Home Assistant's own, and when it finishes the TV shows a **Timer finished**
notification (on Glance) with the timer's name or length. A TV that is off, disconnected
or locked when the timer ends shows nothing later; the `timer_finished` event above still
fires, so an automation can announce it elsewhere. Timer changes also show on the
**Assistant** event entity.

This needs Assist to say which device it speaks for. Assist asks Home Assistant with the
websocket command `bigscreen_bridge/timers/subscribe` (optional `bridge_id`, the bridge's
device id; without it, the only TV), which answers with the TV's `device_id` and its
running timers, and then sends every change (`started`, `updated`, `cancelled`,
`finished`, each with `id`, `name`, `seconds_left`, `total_seconds`, `active`, `ends_at`
in UTC seconds or null while paused, and `language`). An Assist that does not send a
device gets Home Assistant's "this device does not support timers", as before. This has
run in Home Assistant against a stand-in bridge only, not yet with Assist on a TV.

### Using the actions from Assist

The integration adds no sentences of its own: Home Assistant reads custom sentences
only from your configuration. Use a sentence trigger, or expose a script to Assist:

```yaml
automation:
  - alias: Show the front door on the TV
    triggers:
      - trigger: conversation
        command: "show the front door on the TV"
    actions:
      - action: bigscreen_bridge.open_experience
        data:
          experience: camera
          camera_entity: camera.front_door
      - set_conversation_response: "Showing the front door"

script:
  tv_controls:
    alias: TV controls
    sequence:
      - action: bigscreen_bridge.open_experience
        data:
          experience: tv-controls
```

Expose `script.tv_controls` under **Settings → Voice assistants → Expose**. More
examples are in [examples/automations.yaml](examples/automations.yaml).

### Tools for a conversation agent

Five actions answer a conversation agent: what is playing, cards, looking things up, playing a result,
and live sources you choose. [docs/couchloom.md](docs/couchloom.md) says how to give an agent these and the
other actions as tools, [examples/scripts.yaml](examples/scripts.yaml) has the scripts, and
[docs/couchloom-prompt.md](docs/couchloom-prompt.md) a prompt. All of it has been run in Home Assistant
against a stand-in bridge only, not yet with a real bridge, Glance or language model.

## Install

1. In HACS open the menu, choose **Custom repositories**, add
   `https://github.com/Plasma-Bigscreen-Suite/ha-bigscreen-bridge` with type **Integration**.
2. Install **Bigscreen Bridge** and restart Home Assistant.
3. A bridge on the same network segment appears under **Settings → Devices &
   services → Discovered**. Otherwise choose **Add integration → Bigscreen Bridge**
   and enter its address, for example `http://tv.local:8765`.
4. Enter the pairing code the TV shows: open **Bridge Status** from the Bigscreen
   launcher. Until something has paired it shows a code by itself; afterwards press
   OK on its **Pairing** card for a new one. Codes look like `7KQ4-MXD2`, last five
   minutes and work once; Home Assistant receives its own token in exchange. The
   token from `~/.config/bigscreen-bridge/config.json` is still accepted in the same
   field.

HACS shows an update in Home Assistant whenever a new release is published here.

Discovery uses mDNS, which does not cross VLANs. If Home Assistant and the TV are on
different subnets, enter the address by hand.

## Releases

CI comes from [shreyasajj/ci](https://github.com/shreyasajj/ci). Every push to `main`
that passes CI (`report / CI passed`: lint, hassfest, HACS validation and the tests)
is released as the next `vX.Y.Z`, computed from the commit messages since the last
tag (`feat:` minor, `feat!:` major, anything else patch). The release carries
`bigscreen_bridge.zip` with that version stamped into `manifest.json`, which HACS
installs; the repository's `manifest.json` keeps the placeholder `0.0.0`.

## Typed media IDs

| `media_content_type` | `media_content_id` |
| --- | --- |
| `app` | `couchside`, `stremio`, `flimmer`, `vacuumtube` |
| `youtube_video`, `youtube_playlist`, `youtube_search` | video ID, playlist ID, search text |
| `stremio_movie`, `stremio_series` | Stremio ID such as `tt0133093` |
| `stremio_episode` | JSON: `{"series_id": "...", "video_id": "..."}` |
| `flimmer_channel` | channel ID from media browsing |
| `couchside_now_playing`, `couchside_search` | empty, search text |
| `couchside_track`, `couchside_album`, `couchside_artist`, `couchside_playlist` | Music Assistant URI (plays through Music Assistant when its integration has this TV's player; otherwise opens the page) |
| `bigscreen_uri` | a `bigscreen://` deep link |

```yaml
action: media_player.play_media
target:
  entity_id: media_player.living_room_tv_youtube
data:
  media_content_type: youtube_video
  media_content_id: M7lc1UVf-VE
```

## Status

The current version is the latest
[release](https://github.com/Plasma-Bigscreen-Suite/ha-bigscreen-bridge/releases).
Its automated tests run on two Home Assistant versions: this repository's own tests
(`tests/unit`, `tests/component`, against a stand-in bridge) on 2026.12.1, the version
`pytest-homeassistant` pins in `requirements-test.txt`, and the tests against
the real bridge (the bridge repository's `tests/integration`) on 2026.11.2. Pairing
with a code was also tested against the bridge on a real TV, but not yet from a
running Home Assistant. Version 0.2.1 was also tested in a temporary Home Assistant
instance against a real TV. The minimum version in
`hacs.json` (2024.11) is the oldest release that has the APIs used; it has not been
tested there.

## Security

The token is a bearer secret for full control of the TV's apps, volume and display.
The connection is plain WebSocket unless you put the bridge behind TLS, so use it on
a trusted network only.

## License

MIT, see [LICENSE](LICENSE).
