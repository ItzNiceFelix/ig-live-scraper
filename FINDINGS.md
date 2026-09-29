# Instagram Live-Archive Detection + Reliable Subtitle Retrieval

Date: 2026-09-29
Target: `tokomasdamaicantik` (user_id `73790487612`), post `Dd3RbhJEdjv` / media_id `3996739852116809967`
Evidence for the claims below came from a set of throwaway probe scripts
(not published) run against the target account; only the extracted outputs
are reproduced here.

---

## QUESTION 1 — Field that distinguishes a LIVE ARCHIVE from a normal reel

### ANSWER

**`is_post_live_clips_media`** — boolean returned by the **mobile media-info** endpoint.

| media kind | `is_post_live_clips_media` |
|---|---|
| live archive (3h42m stream) | `true` |
| normal reel / video      | `false` |

This field is **NOT available in the web GraphQL** (`PolarisProfilePostsQuery`,
doc_id `28570182382647478`). I dumped the full node for 57 videos of
`tokomasdamaicantik` — the web fragment selects no `is_post_live*`,
`live_broadcast*`, `video_subtitles*`, or `subtype_name_for_REST__` field at all.
`product_type` is `"clips"` and `__typename` is `"XDTMediaDict"` for **both**
live archives and reels, so they are useless as discriminators in the web response.

The only *indirect* web-GraphQL signal is duration: `video_dash_manifest`
carries `mediaPresentationDuration="PT3H42M19.421S"` for the live archive vs
`PT91.766S` for a reel. All 14 live archives measured 3000 s–14000 s; every
reel was < 400 s. Duration is a heuristic — `is_post_live_clips_media` is the
ground truth, so **fetch media info for the candidate video**.

### RAW EVIDENCE — web GraphQL (57 videos, all `product_type=clips`)

Full field union of video nodes in `PolarisProfilePostsQuery`
(`nodes_tokomasdamaicantik.json`). Candidate fields present:
```
'__typename', 'clips_metadata', 'is_dash_eligible', 'longform_clip_metadata',
'product_type', 'video_dash_manifest', 'video_versions', 'video_duration'  <-- (null on web)
```
Fields ABSENT from web fragment: `is_post_live_clips_media`,
`subtype_name_for_REST__`, `video_subtitles_locale`, any `live_broadcast_*`.
```
web gql keys matching live/sub/product/clip/type:
  clips_attribution_info, clips_metadata, enable_media_notes_production,
  is_dash_eligible, longform_clip_metadata, media_type, product_type
```

Duration from `video_dash_manifest` for the target account (selection):
```
Dd3RbhJEdjv  mpd_dur=13339s   "Daily Live Streaming 🥰🤩❤️"      <-- LIVE ARCHIVE
Dd0stBfka_F  mpd_dur=13945s   "Daily Live Streaming 💍💗"        <-- LIVE
Dds-SQmkYmM  mpd_dur=13535s   "Daily Live Streaming 🛒🛍️"        <-- LIVE
DdirFV_EY_n  mpd_dur=13700s   "Daily Live Streaming 🤩💅🏻"       <-- LIVE
DZpG_lcSCa2  mpd_dur=91.77s   "jadi mau pilih mas muda..."     <-- REEL
Dd25Kp3x1uz  mpd_dur=14.23s   "Fashion Necklace 8K..."          <-- REEL
```

### RAW EVIDENCE — mobile media info (`i.instagram.com/api/v1/media/{id}/info/`)

```
=== LIVE 3996739852116809967 -> 200
    is_post_live_clips_media = True
    media_type = 2
    product_type = clips
    subtype_name_for_REST__ = XDTClipsMedia
    video_duration = 13339.419921875
    video_subtitles_locale = id_ID

=== REEL 3920695708411766454 -> 200
    is_post_live_clips_media = False
    media_type = 2
    product_type = clips
    subtype_name_for_REST__ = XDTClipsMedia
    video_duration = 91.76599884033203
    video_subtitles_locale = id_ID
```
Note: `product_type`, `subtype_name_for_REST__`, and `media_type` are identical
for both — only `is_post_live_clips_media` differs.

### Verification set (11 videos, `q1_verify.py`)
```
code           mpd_dur  is_post_live_clips_media
Dd0stBfka_F    13945    True
Ddn0t2ckelG    13940    True
DdlP3MDkSn5    13898    True
DdirFV_EY_n    13700    True
Dds-SQmkYmM    13535    True
DdvIKJcRMcn    11       False
Ddk2zkyRwwJ    11       False
Dd24CKRxETL    12       False
DdvIdKMxZBi    12       False
Dd24oiuxoPX    12       False
DdskT2dxCVz    13       False
```
**11/11 correct.** All 14 live archives on this account returned `True`
(`q2_liveall.py`); all 43 short reels returned `False` (`q2_reel_check.py`).

### Bonus discriminator (mobile only)
`longform_clip_metadata` is `null` for live archives in web GraphQL too — no help.

**RECIPE (Q1):** resolve `pk` from web GraphQL, then
`GET https://i.instagram.com/api/v1/media/{pk}/info/` with the Android UA +
`X-IG-App-ID: 1217981644879628`; read `is_post_live_clips_media`.

---

## QUESTION 2 — Make `video_subtitles_uri` retrieval RELIABLE

### ROOT CAUSE FOUND

`video_subtitles_uri` was "flaky" because the server **only emits it when the
request's `Accept-Language` matches the media's `video_subtitles_locale`**.
Without a matching `Accept-Language`, the server returns only
`video_subtitles_locale` and silently omits the URI. This exactly explains the
"appears once then disappears" observation (the one appearance presumably
carried a matching locale / different default).

### WORKING RECIPE

```
GET https://i.instagram.com/api/v1/media/{media_id}/info/
Headers:
  User-Agent: Instagram 269.0.0.18.75 Android (30/11; 320dpi; 720x1440; samsung; SM-A205F; a20; qcom; en_US; 314665256)
  X-IG-App-ID: 1217981644879628
  Cookie: sessionid=...; ds_user_id=...; csrftoken=...   <-- your own cookie; never commit or share
  Accept-Language: id-ID,id;q=0.9      <-- THE KEY HEADER (must match video_subtitles_locale)
```
Two-step: (1) request once with `Accept-Language: en-US` to read
`video_subtitles_locale`; (2) re-request with `Accept-Language` set to that
locale (underscore -> hyphen). Response then contains `video_subtitles_uri`,
a `.srt` on `*.fbcdn.net`.

Download the URI **without** sending any cookie — the fbcdn URL is directly
fetchable (`urllib.request.urlopen(uri)`), no session needed.

### RAW EVIDENCE — locale is the gate

Same media_id `3996739852116809967`, only `Accept-Language` changed
(`q2_locale.py`):
```
accept-id  ('Accept-Language: id-ID,id;q=0.9')
   -> {'video_subtitles_locale': 'id_ID',
       'video_subtitles_uri': 'https://instagram.fsub8-1.fna.fbcdn.net/v/t39.36743-6/823902787_...n.srt?...'}
plain (no Accept-Language / en-US)
   -> {'video_subtitles_locale': 'id_ID'}          # no uri
locale-id  (X-IG-Locale: id_ID + Accept-Language: id-ID)
   -> {'video_subtitles_locale': 'id_ID', 'video_subtitles_uri': '...'}
```

Locale-vs-no-locale on two reels (`q2_gate.py`):
```
DdsnmSjRfUv  lang=None            locale=id_ID  uri=False
DdsnmSjRfUv  lang=en-US,en;q=0.9  locale=id_ID  uri=False
DdsnmSjRfUv  lang=id-ID,id;q=0.9  locale=id_ID  uri=True    <-- only with matching locale
DdsnmSjRfUv  lang=id              locale=id_ID  uri=True
DZpG_lcSCa2  lang=id-ID,id;q=0.9  locale=id_ID  uri=False   <-- this media has NO subtitle track
```
Second nuance: a matching locale is **necessary but not sufficient** — the media
must actually carry a subtitle track. `DZpG_lcSCa2` advertises `locale=id_ID`
but has no track, so the URI never appears. Presence of
`video_subtitles_locale` is a hint; the URI is the proof a track exists.

### RELIABILITY ESTIMATE

- With `Accept-Language` matching the locale, media `3996739852116809967`
  (3h42m live archive): **10/10 attempts returned the URI** (`q2_reliability.py`).
  ```
  0: HIT  1: HIT  2: HIT  3: HIT  4: HIT
  5: HIT  6: HIT  7: HIT  8: HIT  9: HIT
  HITS 10/10
  ```
- Before the fix (headers `en-US` / none): **0/10** with plain headers,
  and a prior full-header run also 0/10 — i.e. the flakiness was 100% explained
  by the missing locale header, not by transient server behaviour.
- Live archives on target account with a fetchable URI: **13/14**
  (`Ddk1ARtEa0T` has no `video_subtitles_locale` at all -> no track).
- Short reels on target account with a fetchable URI: **13/43**
  (the other 30 simply have no subtitle track; locale matching cannot conjure
  one). Every reel that has `uri=True` also downloads real text.

### SUBTITLE DOWNLOAD PROOF (real Indonesian text)

`Dd3RbhJEdjv` (live archive, 3h42m): downloaded **192,153 bytes / 10,686 lines**
-> saved as `live.id.srt`. First 10 lines:
```
1
00:00:00,545 --> 00:00:03,645
Bosan.

2
00:00:06,045 --> 00:00:09,265
Banjir.

3
00:00:13,045 --> 00:00:16,145
Halo semua

4
00:00:22,805 --> 00:00:28,205
Teleponin Vivi sira. Halo,
halo, halo, halo, halo, halo.

5
00:00:28,205 --> 00:00:32,945
Sambil nunggu ramai aku posting
dulu. Kamu posting ya guys beri
```

Two more live archives downloaded (`q2_dl3.py`):
```
DdqRr2oETyl  140,923 bytes / 7,829 lines  first text: 'Mbak Ima yang merahnya. Mbak'
Dds-SQmkYmM  174,808 bytes / 9,772 lines  first text: 'Telepon Vivi sih Put suruh'
```
A short reel downloaded (`q2_dlreel.py`), `sub_DdsnmSjRfUv.srt`:
```
1
00:00:00,000 --> 00:00:02,821
Mbak aku lagi cari perhiasan
nih buat invest tapi buat

2
00:00:02,821 --> 00:00:05,821
dipakai sehari-hari juga.
Cocoknya yang mana ya? Atau ada
```
=> the retrieved file is genuine Indonesian auto-generated caption text, not an
error page.

### Header variations tested (what did NOT matter)
The following were tried and made **no difference** to URI availability:
- `X-IG-Capabilities: 3brTvw==`, `X-IG-Connection-Type: WIFI`,
  `X-IG-Bandwidth-*`, `X-Pigeon-Session-Id`, `X-IG-Android-ID` (format
  `android-<16 hex>`), `X-MID`, `X-IG-WWW-Claim`, `X-FB-HTTP-Engine`,
  `X-IG-Device-ID`: all give identical results (`q2_probe.py`, `q2_full_mobile.py`,
  `q2_midhdr.py`).
- Host `i.instagram.com` vs `www.instagram.com`: **identical** — both honour the
  locale header (`q2_www.py`).
- `X-IG-App-ID` value: `1217981644879628`, `936619743392459`,
  `124024574287414`, `1772141356226415` all work; none unlocks the URI without
  the locale header (`q2_appids.py`).
- Query params (`?video_subtitles=true`, `include_subtitles=1`, ...): no effect.
- Endpoint `/api/v1/feed/user/{id}/` and `/api/v1/clips/user/`: returned
  `400 feedback_required` ("Try Again Later", `is_spam:true`) — rate-limited for
  this session. `/api/v1/feed/reels_media/` returns stories, not profile posts.
  **These mobile-feed endpoints are NOT needed**; media info is sufficient.

### Other notes
- `video_subtitles_uri` is also referenced by the web JS bundle
  but ONLY inside the home-feed fragment
  `PolarisFeedTimelineRootV2Query` (doc_id `28656671847308707`). That query
  requires an authenticated home-feed client context and returns
  `{"errors":[{"message":"execution error"}]}` for this session. The profile
  posts fragment (`PolarisProfilePostsTabContentFragment`) does **not** select
  subtitle fields, so web GraphQL can never return the URI.
- The DASH manifest (`manifest.mpd`) contains only video + audio
  AdaptationSets — no subtitle/text track.

---

## BOTTOM LINE

1. **Live archive detection:** `is_post_live_clips_media == true` from
   `GET https://i.instagram.com/api/v1/media/{pk}/info/` with the Android UA +
   `X-IG-App-ID: 1217981644879628`. (Web GraphQL cannot tell them apart —
   `product_type` is `clips` for both; only duration hints differ.)
2. **Reliable subtitles:** add `Accept-Language` matching
   `video_subtitles_locale` (e.g. `id-ID,id;q=0.9`) to the same request; the
   response then includes `video_subtitles_uri`, a directly downloadable `.srt`
   with real Indonesian text. 10/10 success for the target live archive once the
   locale header is present.
