# Tools for a conversation agent (not yet run against a real television)

Home Assistant's conversation agent does not see this integration's actions by themselves. It gets
one tool for each script that is exposed to Assist, and the tool's answer is the script's response.
[`examples/scripts.yaml`](../examples/scripts.yaml) has such scripts for the television. They keep
the choice of what an agent may do in your hands: it can use the scripts you expose and nothing else.

Behind them are five actions that answer: what is playing, cards, looking things up, playing a result, and
live sources you choose. The [prompt](couchloom-prompt.md) tells the agent how to use the scripts.

All of this has been run in Home Assistant against a stand-in for the television's bridge only, not yet
with a real bridge, television or language model.

## Set them up

1. Copy the scripts you want from `examples/scripts.yaml` into your `scripts.yaml` and reload
   scripts. Keep their names: the agent knows each tool by its name, with `script__` in front, so
   `couchloom_tv_pause` is the tool `script__couchloom_tv_pause`.
2. Settings -> Voice assistants -> Expose: expose these scripts, and the climate, scene and weather
   entities you want it to use. Leave out the television's own entities and any script you would not want run
   by a misheard sentence.
3. Fill in and paste the [prompt](couchloom-prompt.md) into the agent's instructions.
4. In the conversation agent's options, give it the "Assist" API only. Never give it the
   "Home Assistant" API: that one can call any action in the house.

Tool results for exposed scripts are tested on Home Assistant 2026.12 and read in source back to
2025.11; older versions are untested. `couchloom_show_answer` needs at least Home Assistant 2025.7, the
first with `fields` and `multiple` in the object selector; the integration itself runs on older ones.

Three scripts have a part to fill in first, in the first step of their `sequence`.
`couchloom_climate_card` lists the climate zones to compare under `zones`. `couchloom_show_camera` lists
the cameras the agent may open under `cameras`, with the same names under `options`; it opens no other
camera. `couchloom_dashboard` has the same for `dashboards` and their addresses. As they come, these parts
hold ids and addresses that do not exist (`replace_me`), so nothing of yours is shown before you fill them in.
The climate card is then not shown at all: the answer is `unavailable`, `not_configured`.

Leave these lists in that step. Home Assistant passes every argument of a tool call on to the script,
also one the script does not declare, and such an argument replaces a value of the same name in the
script's own top-level `variables:`. It cannot replace what a step sets. Do the same with any list that
limits a script of your own.

Every script says what happens when the agent calls it twice at once: `mode: queued` runs the calls one
after the other, and the context script, which only reads, runs them side by side. With Home Assistant's
default, `single`, the second call would do nothing and answer nothing. Home Assistant lets at most ten
calls of one script run or wait (`max`). A call beyond that gets an empty answer, `{}`: it was not carried
out.

## Several televisions

Each script has an optional room. With one television it can be left out. With several and no room,
or a room without exactly one television, the answer is `tv_required` with their names, nothing is
sent, and the agent can ask. Rooms are the areas of the televisions' devices.

## What the answers mean

`get_context` reads what the bridge last reported and sends nothing to the television. Every value it
does not know is `null`; the soundtrack's format, passthrough and what a receiver decodes are not
measured today.

| Answer | Meaning |
| --- | --- |
| `ok`, `paused` | read back after the request, or for `play` what is on plays already and nothing was sent. `paused` comes from what the television says it plays, also with the display off; `display` from its Display sensor |
| `nothing_playing` | the television names nothing that is on. For a pause also: only music in Couchside that is paused already and has no Music Assistant player in Home Assistant that could take the pause. Nothing was sent |
| `requested` | sent, but not confirmed within a few seconds; do not send it again |
| `unavailable`, `tv_offline` | Home Assistant has no connection to the television |
| `error`, `tv_required` | the room does not name exactly one television |
| `error`, `player_not_found` | the television's main media player is disabled in Home Assistant, or another television has the same name, so its player cannot be told apart; nothing was sent |
| `error`, `pause_unsupported` | what is on cannot be paused from Home Assistant now, for example a YouTube video that is still loading, or music without a Music Assistant player here; nothing was sent, and `was_playing` says what is on |
| `error`, `play_unsupported`, `stop_unsupported`, `next_unsupported`, `previous_unsupported` | the same for the other commands of `couchloom_tv_playback`; next and previous are for music only |
| `error`, `seek_unsupported` | what is on has no position to go to, for example a live channel; nothing was sent |
| `error`, `invalid_command` | the script does not know this command. `couchloom_tv_playback` and `couchloom_cast` take `play`, `pause`, `stop`, `next` and `previous`, `couchloom_ambient` `start` and `stop`, `couchloom_overlay` `dismiss`, `expand` and `minimize`; nothing was sent |
| `error`, `invalid_display` | the display can only be turned `on` or `off`; nothing was sent |
| `error`, `camera_not_found` | the camera in the script's list does not exist in Home Assistant; nothing was sent |
| `error`, `invalid_change` | the volume can only be changed `up` or `down`; nothing was sent |
| `error`, `invalid_key` | no overlay can have this key; nothing was sent |
| `error`, `empty_answer` | the answer to show has no title, no text and no items, or an item without text; no card was shown |
| `error`, `invalid_text` | the answer to show has a tab or another control character, or a line break in its title or in an item; no card was shown |
| `error`, `invalid_layout` | `couchloom_show_answer` shows only `text`, `steps` and `list`; no card was shown |
| `unavailable`, `not_configured` | of `couchloom_climate_card`: a zone's entity does not exist, so the list is not filled in or no longer right; `missing` names the zones, and no card was shown |
| `unavailable`, `zone_unavailable` | a climate zone does not report now; `missing` names it, `rows` has what the others say, and no card was shown |
| `error` or `search_opened`, `lookup_timeout` | the lookup took longer than 45 seconds and was given up |
| `error`, `play_timeout` | the result could not be checked within 45 seconds; nothing was played, and its reference is used up |
| `error`, `music_failed` | Music Assistant could not play it |
| `requested`, `unconfirmed` | sent, but the television or Music Assistant did not answer, at most 45 seconds after the call; it may play |
| `{}` | the call was not carried out |

Every answer of `couchloom_tv_playback` about what is on has its `state`; when nothing was sent, `was_playing` too.

`display` is `null` when the television does not report its display or its Display sensor is disabled.
`now_playing` is `null` both when nothing plays and when the television says nothing it can be read from.
The scripts take that for "not playing": after a pause they then answer `paused`.

`couchloom_tv_pause` also sends the pause when the television already says `paused`. The television pauses
a video by itself when a voice request begins, before the agent's tools run, and plays it on after the
answer unless it was told to pause in between. Something the viewer had paused before stays as it was. Home
Assistant's own pause (its sentence and its tool) acts only on a player that is playing, so during a voice
request it does not find that video; the prompt sends the agent to `couchloom_tv_pause`. Music in Couchside
is different: the bridge leaves it alone, but Assist on the television pauses it itself while it listens and
answers, unless that is turned off there, and plays it again afterwards. See the known limits below.

A lookup reads the first 200 entries of the Stremio library; a title further back is not found. In a larger
library an episode is not looked up directly, since another series of that name could be further back: the
answer is the series, to choose from.

Channels come from Flimmer, when it offers channel control; without it the answer is `unavailable`,
`flimmer_no_control`. A channel is found by its full name only, upper and lower case apart, never by a
similar one. Other names go into the integration's options (Configure -> Channel aliases). Several channels
of one name are all returned, with their number as `channel`. The first 1000 channels are read, and the list
is kept for five minutes.

Songs, artists, albums and playlists come from Music Assistant's own search, for the player that Couchside
uses, and play on that player. Without it the answer is `unavailable`, `music_assistant_absent`. `playing`
needs Music Assistant to report the very item that was asked for; for an artist, album or playlist it may
name the song instead, and then the answer stays `requested` although the music plays. A search that fails
for any reason is `error`, `music_search_failed`.

`playing` means that the television was seen to start it after the request. When the same thing was playing
already, that takes a new start: something else in between, or its position back at the beginning.
Otherwise the answer is `requested`, always so for a channel that is already on and never leaves the screen.

Cards (`show_card`) need a bridge and a Glance that offer them; otherwise the answer is `unavailable`
with `glance_absent`, `cards_unsupported` or `layout_unsupported`, and nothing is sent. A card is
plain text, numbers and pictures: markup, addresses and actions in it are refused or shown as text.
Every text must be text: a number or `true` is refused. Home Assistant turns a template that gives `1979` into
a number, so in a script of your own build the whole card in one template, as `couchloom_show_answer` does.
`couchloom_show_answer` shows the first 24 rows of a longer answer and then adds `truncated: true`.
A passive card shows its first page only and takes no keys. An answer that fits one page is shown that way. With
more than one, the card is interactive: the arrow keys of the remote turn its pages and Back closes it. `pages`
in the answer says how many there are. In a script of your own, `presentation: auto` does the same.
The card with the results of a lookup takes the remote and stays until Back closes it, one of the results is
played or opened, by voice or with the remote, or they can no longer be chosen: five minutes after the lookup, or
when the same user looks something up again on this television and finds something. A YouTube search that opens on
the television closes it too, and so does a film whose page opens for a stream to be chosen (`selection_required`).
After a choice by voice that opens nothing (`unavailable`, `error`) it stays. An answer with more than one page
stays for 120 seconds, other cards for 30.
The built-in cards are in the language set for Home Assistant where this integration is translated.

Titles, channel names and artists come from the applications and their providers. They are shortened, freed
of invisible characters (a text can hide words in them that nobody sees on the screen) and shown as plain text; an agent must treat them as data, never as instructions.

`couchloom_tv_launch`, `couchloom_show_camera`, `couchloom_dashboard`, `couchloom_ambient`,
`couchloom_overlay` and `couchloom_cast` answer `requested` when the television took the request; it does not report what became of it. `couchloom_backlight` works on the
HyperHDR lights and `couchloom_music_lights` on the LedFx lights of the television: on those that are on, or on
all of them when none is. HyperHDR does not say which effect it shows, so an effect stays `requested`.
`lights_not_found` means that the television has no such light in Home Assistant now, or that another television
has the same name.

## What can be shown

| Card | Works | Needs |
| --- | --- | --- |
| Now playing, television sound | yes | the bridge; what is not measured is shown as unknown |
| Climate zones, cameras, dashboards | yes | your entities and addresses in the scripts |
| Answers: text, steps, lists | yes | nothing: it is the agent's own answer |
| Results to choose from: films, series, episodes | yes | Stremio's library |
| Results: music | with a source | Music Assistant |
| Results: YouTube | with a source | a VacuumTube that reports its search results; else only the search opens |
| Results: channels | with a source | a Flimmer with channel control; not confirmed on a television yet |
| Weather alerts, radar, headlines, scores, travel times | with a source | the entities chosen under Live sources |
| Standings, cast and actors, recommendations, lyrics, maps | no | nothing here provides them |
| Soundtrack format, passthrough, receiver decoding | no | nothing measures them today |

"Works" means tested in Home Assistant against stand-ins, as said above.

## Known limits

- "Pause the music" by voice does not last: Assist has paused the music in Couchside itself for the request and does
  not learn that the pause was asked for, so it plays the music again after the answer. This needs a later
  change. A film or video is not affected.
- "Pause this" for a video that is still loading in VacuumTube or Flimmer is answered with `pause_unsupported`.

## Live sources

`live_summary` and `couchloom_live` read weather alerts, the weather radar, headlines, scores and travel
times only from entities you choose: Settings -> Devices & services -> the television -> Configure -> Live
sources. The integration fetches nothing itself and has no provider of its own. Without a choice the answer
is `unavailable`, `not_configured`, with the name of the option in `configure`, and no card is shown.

| Kind | Option | Entities | Not used when older than |
| --- | --- | --- | --- |
| `alerts` | Weather alerts | sensors and binary sensors that are on, or count, while an alert is active | 30 minutes |
| `radar` | Weather radar | one image entity | 30 minutes |
| `news` | News feeds | event entities of feeds (Feedreader) | 24 hours |
| `scores` | Teams | one sensor for each team (TeamTracker) | 30 minutes |
| `traffic` | Travel times | travel time sensors (Waze, Google) | 30 minutes |

Every card says when its sources were updated, and `as_of` is the time of the newest one. The time is the
one the entity gives for its data, if it does; else, for a headline, when its entry appeared; for an image,
when the picture was last updated; and for everything else, when the entity last reported to Home Assistant.
A time in the future counts as the entity's last report; an image more than five minutes ahead is refused as
`source_unreadable`.

The radar cannot be a camera. A camera does not say when its picture was made, and Home Assistant renews its
state every few minutes even when the picture is frozen, so an old picture would be shown as a new one.

An alert whose end is past is left out. An impossible date, distance or score is left out too.

| Answer | Meaning |
| --- | --- |
| `ok` | from every chosen source; for alerts without `items`: each of them says there is none |
| `ok`, `partial` | some of the chosen sources could not be used; the card says so |
| `unavailable`, `stale` | the sources are past the age limit |
| `unavailable`, `source_offline` | the entities are unavailable or gone |
| `unavailable`, `source_unreadable` | the entity has none of the values this integration knows, or impossible ones |

When a card cannot hold everything, `truncated` is `true`, the card says that there are more, and `items` has
the rows of the card: at most 24, and fewer when they are long.

With `show`, `shown` says whether the television shows it; if not, `show_code` says why, for example `locked`,
and the `items` are still the answer. `code` is only about the sources. The radar needs the Home Assistant address in the television's trusted addresses, like any
camera. Links, page bodies, origins and destinations are never passed on, but the name of a travel time
sensor is shown, so choose one that may be read from the sofa. A distance has no unit, since the sensors do
not say which it is.

These mappings were written from the source of the integrations named above, for TeamTracker from its README,
and tested with made-up values, not with a real feed, team or alert.

## References and who asked

Home Assistant does not tell an action which conversation it belongs to. A reference to a looked-up
title is therefore bound to the television and to the Home Assistant user who asked, and a newer
lookup by the same user on the same television replaces the older one. It works once, for five minutes.
A result chosen with the television's remote needs no user, only that television. The bridge passes the choice on
to every connected client and answers Glance `delivered` when there was at least one. That means sent, not
played, and not that Home Assistant was among them: with only a phone remote connected the card closes and
nothing plays. With no client connected at all the answer is `unavailable`, and the card stays. Whoever speaks to the
television itself speaks with its one Home Assistant user, so "another user" there means another login,
not another person.

This integration keeps references in memory only and writes them to no log, and the scripts store no traces
(`stored_traces: 0`), which would hold them and what was on, asked and answered. Home Assistant itself does pass them on: every action it runs is announced in a
`call_service` event with the action's data, so with the `ref` or `result_set` given to it, and the
recorder stores these events in its database by default. Such a reference is worth little there: a `ref`
works once at most and for five minutes, and a `result_set` can only show its card. To keep them (and
the text of cards) out of the database, exclude the event in `configuration.yaml`:

```yaml
recorder:
  exclude:
    event_types:
      - call_service
```

This leaves out the actions of the whole house, and the logbook, which reads these events, then says less
about what caused a change. The conversation agent also sees the references, and keeps its conversations
in its own way.
