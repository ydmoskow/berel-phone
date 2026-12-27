# Berel Phone

**Call a chavrusa, or bring one to your meeting.** Berel Phone is a voice-first Torah learning partner you reach with an ordinary
phone call. "Berel" is an elderly Flatbush talmid chacham: warm, sharp, a little Yiddish in his
English, and strict about sources. He speaks **English, Hebrew and Yiddish** and follows the caller's language by ear. He looks things up in the [Sefaria](https://www.sefaria.org)
library mid-call and only cites what he actually fetched.

Built for the **Twilio Voice AI Hackathon, Track 2: Voice-First NPC**. Berel is a character you
meet by voice: dial his number, or send him into a Zoom / Google Meet where he listens and answers when
someone says his name ([Meeting Berel](#meeting-berel-berel-joins-your-zoom-or-google-meet-twilio-voice-sdk--conversation-relay)).

![Architecture](docs/architecture.png)

## What happens on a call

1. The caller dials your Twilio number. Twilio fetches TwiML from `POST /twiml`.
2. The TwiML is `<Connect><ConversationRelay>`: Twilio answers with Berel's greeting and opens a
   WebSocket to `wss://<host>/ws`.
3. Twilio does all the audio work: speech-to-text, text-to-speech with a Twilio-offered voice,
   turn-taking and barge-in. Our server only ever sees **text**.
4. For each caller turn (`prompt` message) the server streams the turn to Google Gemini, which may
   call Sefaria tools (fetch a text, search, find commentaries, today's calendar). Before a lookup
   the server says a short filler ("Let me open that up.") so the caller never sits in silence.
5. Gemini's answer is streamed back to Twilio as `text` tokens the moment they arrive; the reply
   finishes with `last: true`.
6. If the caller talks over Berel, Twilio sends `interrupt`; the server cancels the generation and
   keeps only the words the caller actually heard (`utteranceUntilInterrupt`) in the history.
7. When the caller says goodbye, Gemini calls `end_call`; Berel says *"Okay, if that's all, I'm
   going to end the call now. Kol tuv!"* and the server sends the `end` message.

```mermaid
sequenceDiagram
    participant C as Caller
    participant T as Twilio Conversation Relay
    participant S as berel-phone (FastAPI)
    participant G as Gemini
    participant F as Sefaria API
    C->>T: dials number
    T->>S: POST /twiml (X-Twilio-Signature)
    S-->>T: <Connect><ConversationRelay url="wss://.../ws"> + <Language en-US/he-IL/de-DE>
    T->>S: WebSocket handshake /ws (X-Twilio-Signature)
    T->>S: {"type":"setup", callSid, ...}
    T-->>C: welcome greeting (TTS)
    C->>T: speech
    T->>S: {"type":"prompt","voicePrompt":"...","last":true}
    S->>G: stream turn + history + tools
    G-->>S: function call get_text(ref)
    S->>T: {"type":"text","token":"Let me open that up.","last":true}
    S->>F: GET /api/v3/texts/{ref}
    F-->>S: text (trimmed)
    S->>G: function response
    G-->>S: streamed answer
    S->>T: {"type":"text","token":"...","last":false} ... {"last":true}
    T-->>C: speech (TTS)
    C->>T: barge-in
    T->>S: {"type":"interrupt","utteranceUntilInterrupt":"..."}
    S->>S: cancel generation, trim history
    C->>T: "thanks, bye"
    S->>T: goodbye text, then {"type":"end"}
```

## How it uses Conversation Relay

Everything below follows Twilio's docs (links at the bottom).

| Feature | Where | What we do |
|---|---|---|
| `<Connect><ConversationRelay>` | `berel_phone/twiml.py` | `url` (wss), `welcomeGreeting`, `language="en-US"`, `ttsProvider="Google"`, `voice="en-US-Chirp3-HD-Charon"`, `transcriptionProvider="Deepgram"`, `speechModel="nova-3-general"`, `interruptible="any"`, `dtmfDetection="true"`, `reportInputDuringAgentSpeech="dtmf"`, `hints` (Gemara vocabulary) |
| `<Language>` elements | `twiml.py` | `en-US` (Google Chirp3 HD Charon + Deepgram), `he-IL` (Google `he-IL-Wavenet-D` + Deepgram `nova-3-general`; Twilio rejects Google `long` for he-IL with error 64101) and `de-DE` (Deepgram `nova-3-general`: the recognizer for Yiddish callers, see [Yiddish](#yiddish)) |
| `setup` | `session.py` | stores `callSid` |
| `prompt` | `session.py` | handled when `last` is true; starts a streamed reply |
| `interrupt` | `session.py` | cancels the reply task; history keeps only `utteranceUntilInterrupt` |
| `dtmf` | `session.py` | `1` English, `2` Hebrew, `3` Yiddish |
| `error` / `info` | `session.py` | logged |
| outbound `text` | `session.py` | tokens streamed as they come; `last: true` closes each talk cycle; `lang` on the first token of a reply picks the reply language |
| outbound `language` | `session.py` | `{"type":"language","ttsLanguage":"he-IL","transcriptionLanguage":"he-IL"}` when the caller presses 2 or Gemini calls `switch_language`; for Yiddish `{"ttsLanguage":"en-US","transcriptionLanguage":"de-DE"}` (TTS and STT switched separately) |
| outbound `end` | `session.py` | ends the session after the goodbye line, with `handoffData` |
| `X-Twilio-Signature` | `security.py`, `main.py` | validated on `POST /twiml` (URL + sorted form params) and on the WebSocket handshake (signed over the `wss://` URL) |

### Voice choice

* **English: Google `en-US-Chirp3-HD-Charon`.** Twilio's TTS voice list offers Google's Chirp3 HD
  generative voices to Conversation Relay. Charon is a deep, calm, unhurried male voice, the best
  fit for an elderly scholar among the male options listed (Charon, Fenrir, Orus, Puck). Fenrir
  is excitable and Puck is upbeat; Orus is a fine alternative (`VOICE=en-US-Chirp3-HD-Orus`).
  Google voices also accept SSML, which ElevenLabs v3/v4 do not.
  No listed voice is truly "old", so the age, warmth and Yiddish lilt come from the *writing*
  (persona: word choice, Ashkenazi transliteration, sentence rhythm).
* **Hebrew: Google `he-IL-Wavenet-D`** (male neural voice from the same Twilio list; `he-IL-Wavenet-B`
  is the other male option). STT for Hebrew uses Deepgram `nova-3-general` (Twilio rejects Google `long` for he-IL).
* Any voice Twilio lists can be swapped in through env vars (`TTS_PROVIDER`, `VOICE`, `HE_VOICE`, ...),
  including ElevenLabs voice IDs (append `-v4` as Twilio recommends).

### Language handling

* The call starts in English. Modes are defined in `berel_phone/languages.py`; every TTS/STT code a
  mode can switch to is declared with `<Language>` (Twilio requires a language to be configured
  before you switch to it or tag tokens with it).
* **Language by ear:** the caller is heard with Deepgram nova-3 `multi` (automatic language detection, set with
  `transcriptionLanguage="multi"` and a declared `<Language code="multi">`, which Twilio requires to carry an ElevenLabs
  voice that is never used). When the caller starts speaking Hebrew or Yiddish, or asks for it, Gemini calls
  `switch_language` and only the voice changes. Turn it off with `AUTO_DETECT_LANGUAGE=false`.
* **Keypad (unannounced):** **1** English, **2** Hebrew, **3** Yiddish (works even while Berel is
  talking). The greeting does not mention them, so the call never sounds like a phone tree.
* **By voice:** Gemini has a `switch_language` tool (`"en-US"`, `"he-IL"`, `"yiddish"`); when the caller
  asks for another language it calls it and the server sends the docs' `language` message, which
  sets `ttsLanguage` and `transcriptionLanguage` (separately for Yiddish).
* **Per reply:** the server looks at the first sentence of each reply. A Hebrew-letter reply is
  tagged `lang: "he-IL"` on its first token (and keeps its Hebrew letters); a Latin-letter reply is
  tagged `en-US` and has any stray Hebrew letters and markdown stripped, so the TTS never reads
  Hebrew in an Israeli accent or pronounces asterisks. Berel transliterates quotes in Ashkenazi
  pronunciation instead ("Bereishis boro Elokim...").
* Automatic language detection (`multi`) needs Deepgram STT and ElevenLabs TTS and Hebrew is not in
  the documented defaults, so it is not used.

### Yiddish

The owner asked: *"He should speak English, Hebrew and Yiddish."* The catch: **none of the speech
providers Conversation Relay can use supports Yiddish** (`yi`). Checked December 2026:

| Provider (role in Conversation Relay) | Yiddish? | Source |
|---|---|---|
| Conversation Relay itself: STT = Google or Deepgram; TTS = Google, Amazon or ElevenLabs | n/a | https://www.twilio.com/docs/voice/twiml/connect/conversationrelay |
| Twilio TTS voice list (Google, Amazon Polly voices offered to Conversation Relay) | no `yi` voice; `he-IL` and `de-DE` voices yes | https://www.twilio.com/docs/voice/twiml/say/text-speech#available-voices-and-languages |
| Conversation Relay default voices / ElevenLabs on Twilio | no Yiddish entry | https://www.twilio.com/docs/voice/conversationrelay/voice-configuration |
| Google Cloud Speech-to-Text | no Yiddish (Hebrew yes) | https://cloud.google.com/speech-to-text/docs/speech-to-text-supported-languages |
| Google Cloud Text-to-Speech | no Yiddish (Hebrew, German yes) | https://cloud.google.com/text-to-speech/docs/list-voices-and-types |
| Deepgram (nova-3, flux) | no Yiddish (German, Hebrew yes; `flux-general-multi` code-switches en/de/...) | https://developers.deepgram.com/docs/models-languages-overview |
| ElevenLabs models (v3, v4, Flash) | no Yiddish in any model's list (Hebrew yes) | https://elevenlabs.io/docs/overview/models |

A `<Language code="yi">` would therefore be an invalid provider combination, and Twilio ends such a
session with error 64101 before it reaches us. So Yiddish is a **mode built only from documented,
supported pieces**:

* **Voice (TTS): the same English voice, `en-US` Google `en-US-Chirp3-HD-Charon`, reading Yiddish
  written in YIVO-style Latin transliteration** (`YI_TTS_LANGUAGE=en-US`, default). YIVO spelling
  (sh, ts, z, v, ey, ay, oy, u, final e) maps almost one-to-one onto English letter sounds, so the
  English voice reads it closely; the main loss is the guttural *kh*, which can come out closer to
  *k*. The result sounds like what Berel is: an American-born Flatbush Yid speaking Yiddish, in the
  same voice the caller already knows. Gemini writes YIVO romanization reliably, and the existing
  sanitizer keeps it free of Hebrew letters.
* **Hearing (STT): Deepgram `nova-3-general` in German (`de-DE`)** (`YI_TRANSCRIPTION_LANGUAGE=de-DE`,
  default; this is exactly Twilio's documented default STT for `de-DE`). Most everyday Yiddish is
  Germanic, so a German recognizer turns *"ikh veys nisht vos der rebe hot gezogt"* into something
  like *"Ich weiß nicht, was der Rebbe hat gesagt"*, which Gemini reads back as Yiddish without
  trouble. A Hebrew or English recognizer would force Yiddish into the wrong words far more often.
  Loshn-koydesh words (Gemore, Toysfes) suffer most; the prompt tells Gemini to guess them from
  context and never to answer in German.
* **Writing (prompt):** `prompts.py` adds Yiddish rules: heimishe, Chassidish/Litvish-neutral
  Yiddish of an elderly Flatbush Yid, no Daytshmerish, sources still looked up and cited by name
  ("Rashi zogt..."), titles in Yiddish form (Brokhes, Toysfes, Bereyshis), a quote of at most a line
  then said over in Yiddish. `persona.md` has the style notes.
* The `de-DE` `<Language>` entry also carries a voice (`de-DE-Chirp3-HD-Charon`) because the element
  takes one; replies are never tagged `de-DE`, so it is never heard.

Alternatives, all switchable by env var:

| Option | Setting | Trade-off |
|---|---|---|
| **Hebrew voice reading Yiddish in Hebrew letters** | `YI_TTS_LANGUAGE=he-IL` | Authentic script, but the Israeli Hebrew voice guesses vowels from Hebrew, mispronounces many Yiddish words and reads loshn-koydesh words the Israeli way (Shabbat, not Shabes). Berel then writes unpointed heimish spelling (no nekudos, double letters as two letters) to give it the best chance |
| English recognizer for Yiddish | `YI_TRANSCRIPTION_LANGUAGE=en-US` | Better for callers who mix a lot of English and Yeshivish terms (the `hints` list helps); Germanic Yiddish words come out as odd English. No extra `<Language>` entry |
| Hebrew recognizer for Yiddish | `YI_TRANSCRIPTION_LANGUAGE=he-IL` | Yiddish forced into Hebrew words; only useful for very loshn-koydesh-heavy speech |
| Deepgram `multi` / `flux-general-multi` (en+de code-switching) | not wired in | Attractive for English-Yiddish mixing, but Twilio requires ElevenLabs TTS on a `multi` language and the combination with a Google voice is undocumented; not risked without a test call |
| ElevenLabs v4 voice for Yiddish | not wired in | Expressive, but no ElevenLabs model lists Yiddish, and `en-US` is already taken by the English voice; would need its own language code and a voice ID chosen by ear |
| Turn Yiddish off | `ENABLE_YIDDISH=false` | Greeting, keypad 3 and the tool option disappear |

When `YI_TRANSCRIPTION_LANGUAGE` is `en-US` or `he-IL`, the `YI_TRANSCRIPTION_PROVIDER`/`YI_SPEECH_MODEL`/`YI_TTS_PROVIDER`/`YI_VOICE`
settings are ignored and the English or Hebrew `<Language>` entry is reused. **Verify on a test call**
how Yiddish sounds and is understood before demoing it.

## Meeting Berel: Berel joins your Zoom or Google Meet (Twilio Voice SDK + Conversation Relay)

The same Berel can sit in on a group video meeting. He listens quietly and answers only when someone
says his name ("Berel, what does Rashi say here?"); the passage he opens appears on his video tile.
Twilio does all the listening, turn-taking, barge-in and speaking here too. The new piece is *how the
meeting audio reaches Twilio*: a meeting bot whose camera is a webpage that places a Twilio Voice SDK
call.

![Meeting Berel architecture](docs/meeting-architecture.png)

<img src="docs/meeting-tile.jpg" alt="Berel's tile in a Google Meet test: speaking, with the Rashi he fetched from Sefaria on screen" width="640">

*Berel's video tile in a live Google Meet test (2026-12-27): he was asked "Berel, what does Rashi say on the first posuk in Bereishis?", fetched Rashi from Sefaria, and answered by voice through Conversation Relay while the passage showed on his tile.*

```
meeting link -> POST /api/meet/join -> Recall.ai bot "Berel" joins the meeting
                                        camera = GET /meet/page?t=... (our webpage, 1280x720)
inside the bot:  page microphone = the meeting's audio, page speakers = heard by the meeting
the page:        Twilio Voice JS SDK  --Device.connect({t})-->  TwiML App (Voice URL POST /twiml/meet)
/twiml/meet  ->  <Connect><ConversationRelay url="wss://.../ws/meet" interruptible="speech"
                 interruptSensitivity="medium" ignoreBackchannel="true"
                 reportInputDuringAgentSpeech="speech"><Parameter name="mid" .../>
/ws/meet     ->  MeetingSession: every utterance in the room arrives as a `prompt`; Berel answers only
                 when addressed, with the room talk since his last turn as context; Gemini + Sefaria
                 tools; the reply streams back as `text` tokens and Twilio speaks it into the meeting
sources      ->  the server pushes the fetched passage to the page as a Voice SDK user-defined message
                 (POST /Calls/{CallSid}/UserDefinedMessages), so the card appears on Berel's tile
```

| Piece | File | What it does |
|---|---|---|
| Join form + admin API | `static/join.html`, `berel_phone/meeting.py` | `GET /meet` form (paste a link + admin code); `POST /api/meet/join` creates the Recall bot (`variant: web_4_core`, `bot_name: Berel`, `output_media.camera.kind: webpage`); `GET /api/meet/status`, `POST /api/meet/stop` |
| Camera page | `static/meet.html`, `meet.css`, `meet.js` | Twilio Voice SDK 2.x (`Twilio.Device`, vendored, Apache-2.0); ring/hang-up tones off; portrait moves with `call.on("volume")`; `call.on("messageReceived")` shows state + one compact source card; centred column so phone crops still show him; colour-blind-safe states (icon + words, blue/orange) |
| Access token | `berel_phone/twilio_api.py` | HS256 JWT with a Voice grant limited to the one TwiML App (`outgoing.application_sid`, no incoming), signed with an API Key secret; page tokens are short-lived HMAC tokens per meeting |
| TwiML | `berel_phone/twiml.py` | meeting variant: no greeting, no DTMF, barge-in on speech, speech reported during agent speech, Berel's name in `hints`, `<Parameter name="mid">` |
| Meeting brain | `berel_phone/meet_session.py`, `prompts.py` (`MEETING_PROMPT`) | name detection (English + Hebrew + common ASR spellings), "Berel?" -> "Yes?" then the next words, follow-ups for 30 s after he speaks, "wait"/"Berel, stop" cuts him off, "Berel, please leave the meeting" -> goodbye, `end`, bot leaves; copyrighted translations are not shown on the card |
| One-time Twilio setup | `POST /api/admin/twilio-setup` | proven against Twilio itself, either with the account's Auth Token (header `x-twilio-auth-token`: the server creates the API Key, and keeping the Auth Token also turns on `X-Twilio-Signature` checks) or with an API Key the owner created via the Twilio REST API (`{"api_key_sid","api_key_secret"}`, checked against `TWILIO_ACCOUNT_SID`). The server then creates or updates the TwiML App and saves everything in one Secret Manager secret (`TWILIO_CONFIG_SECRET`) with its own service account. No secret is typed into a terminal or committed |

**Run a meeting:** open `https://<service>/meet`, paste the Zoom / Meet / Teams link, enter the admin
code, press *Send Berel*. In Google Meet, admit "Berel" from the waiting room. Then say "Berel, ..."
to ask; "Berel, please leave the meeting" to send him off (or *Ask Berel to leave* on the form).

**Configuration (env):** `RECALL_API_KEY` (secret), `RECALL_BASE` (default
`https://us-west-2.recall.ai/api/v1`), `ADMIN_CODE` (secret), `TWILIO_ACCOUNT_SID`,
`TWILIO_CONFIG_SECRET` (Secret Manager secret name) or the explicit `TWILIO_API_KEY_SID`,
`TWILIO_API_KEY_SECRET`, `TWILIO_TWIML_APP_SID`; optional `MEETING_GREETING` (empty = joins silently),
`MEETING_INTERRUPT_SENSITIVITY` (`medium`), `MEETING_MAX_MINUTES` (55: Cloud Run closes WebSockets at
60 min), `MEETING_MAX_BOTS_PER_DAY` (6). Deploy with `--max-instances 1` (meeting records live in memory).

**Cost per meeting hour (list prices, Dec 2026):** Conversation Relay $0.07/min + Voice SDK leg
$0.004/min = about **$4.44/h** on Twilio, plus the Recall.ai bot (about $0.35/h on its startup plan
with the 4-core variant) and Gemini tokens only when he answers. Berel stays connected for the whole
meeting, so the Twilio minutes run while he listens.

## Grounding

The system prompt (`berel_phone/prompts.py`) puts the phone rules and source rules first, then the
editable persona (`berel_phone/persona.md`):

* Fetch before quoting or attributing. Name only references a tool returned in this call.
* If a lookup fails, say so honestly; an own idea must be labeled as such.
* No screen: say references aloud, quote a line or two at most, short turns, few questions.
* Plain text only (no markdown, no Hebrew letters in English), numbers written the way they're said.

Sefaria tools (`berel_phone/sefaria.py`, `tools.py`), all trimmed for voice:

| Tool | Endpoint |
|---|---|
| `get_text(ref)` | `GET /api/v3/texts/{ref}?version=source&version=english&return_format=text_only` |
| `search_texts(query, book?)` | `POST /api/search-wrapper` |
| `get_links(ref, category?)` | `GET /api/links/{ref}?with_text=0` |
| `get_calendar()` | `GET /api/calendars?diaspora=0` (Israel; `SEFARIA_DIASPORA=true` for diaspora) |
| `resolve_name(name)` | `GET /api/name/{name}` |

Ashkenazi and Yiddish titles from the caller or the model (Kesubos, Brachos, Bereishis, Tosfos, Brokhes, Toysfes...) are mapped to
Sefaria's titles before the request. If `SEFARIA_API_KEY` is set it is sent as `x-api-key`.

## Setup

### 1. Accounts and keys

* **Twilio** account with a Voice-capable phone number. In the Console, accept the *Predictive and
  Generative AI/ML Features Addendum* (Voice > Settings), which Conversation Relay requires.
* **Gemini API key** from Google AI Studio.
* Optional **Sefaria API key** (the public API works without one).

### 2. Configure

```bash
cp .env.example .env      # then fill in your own values; .env is git-ignored
```

| Variable | Required | Meaning |
|---|---|---|
| `PUBLIC_BASE_URL` | yes | Public https URL of the server (ngrok or Cloud Run), no trailing slash |
| `TWILIO_AUTH_TOKEN` | strongly | Validates `X-Twilio-Signature`. If unset, validation is skipped with a loud warning |
| `GEMINI_API_KEY` | yes | Gemini key |
| `GEMINI_MODEL` | no | Default `gemini-4-hydrogen` (Google's current fast tier). `gemini-3.8-flash` also works |
| `GEMINI_THINKING_LEVEL` | no | e.g. `low` to cut latency |
| `SEFARIA_API_KEY` | no | Sent as `x-api-key` |
| `SEFARIA_DIASPORA` | no | `false` (Israel, default) or `true` |
| `TTS_PROVIDER`, `VOICE`, `TRANSCRIPTION_PROVIDER`, `SPEECH_MODEL` | no | English voice/STT |
| `ENABLE_HEBREW`, `HE_TTS_PROVIDER`, `HE_VOICE`, `HE_TRANSCRIPTION_PROVIDER`, `HE_SPEECH_MODEL` | no | Hebrew voice/STT |
| `ENABLE_YIDDISH`, `YI_TTS_LANGUAGE`, `YI_TRANSCRIPTION_LANGUAGE`, `YI_TRANSCRIPTION_PROVIDER`, `YI_SPEECH_MODEL`, `YI_TTS_PROVIDER`, `YI_VOICE` | no | Yiddish mode (defaults: `true`, `en-US`, `de-DE`, `Deepgram`, `nova-3-general`, `Google`, `de-DE-Chirp3-HD-Charon`); see [Yiddish](#yiddish) |
| `WELCOME_GREETING`, `STT_HINTS`, `PERSONA_FILE`, `END_CALL_DELAY_S`, `LOG_LEVEL` | no | Tuning |

### 3. Run locally with ngrok

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ngrok http 8080                       # copy the https URL into PUBLIC_BASE_URL in .env
set -a && source .env && set +a
uvicorn berel_phone.main:app --port 8080
curl http://localhost:8080/health
```

In the Twilio Console open your number > **Voice Configuration** > *A call comes in*: **Webhook**,
`https://<your-ngrok-host>/twiml`, **HTTP POST**. Save and call the number.

### 4. Deploy to Google Cloud Run

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com

# store secrets once (values are read from your terminal, never written to the repo)
printf %s "$GEMINI_API_KEY"    | gcloud secrets create gemini-api-key --data-file=-
printf %s "$TWILIO_AUTH_TOKEN" | gcloud secrets create twilio-auth-token --data-file=-
# let the Cloud Run runtime service account read them (roles/secretmanager.secretAccessor)

gcloud run deploy berel-phone --source . --region us-central1 \
  --allow-unauthenticated --timeout 3600 --session-affinity \
  --min-instances 0 --max-instances 3 \
  --set-secrets GEMINI_API_KEY=gemini-api-key:latest,TWILIO_AUTH_TOKEN=twilio-auth-token:latest \
  --set-env-vars SEFARIA_DIASPORA=false
```

Then set `PUBLIC_BASE_URL` to the service URL Cloud Run printed and redeploy (or
`gcloud run services update berel-phone --update-env-vars PUBLIC_BASE_URL=https://...`), and point the
number's Voice webhook to `https://<service-url>/twiml`.

`--allow-unauthenticated` is needed because Twilio calls the service; the signature check is what
keeps strangers out. `--timeout 3600` lets a WebSocket (a call) live up to an hour. The health path
is `/health` (Cloud Run reserves some paths ending in `z`).

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
python scripts/smoke_sefaria.py      # optional live check of the Sefaria endpoints (network)
```

The tests use a fake LLM and a fake Sefaria (httpx `MockTransport`), so they need no keys or network:
TwiML generation, `setup -> prompt -> streamed text -> last=true`, filler before a tool call,
interrupt cancelling generation and trimming history, DTMF/tool language switching (English, Hebrew and
Yiddish, including the Yiddish TTS/STT split and the Hebrew-letter variant), goodbye -> `end`,
signature validation (including Twilio's published example vector) on `/twiml` and on the WebSocket
handshake, Gemini history handling with function calls, and Meeting Berel (name detection, quiet
listening with room context, "Berel?" -> "Yes?", follow-ups, stop and leave, source cards and the
copyright rule, the join API with a fake Recall, page tokens, the Access Token signature, meeting TwiML,
and the Twilio setup endpoint with a fake Twilio API).

## Cost notes (check current price pages)

* **Twilio:** phone number rental, per-minute inbound voice, plus a per-minute Conversation Relay
  charge (which covers STT and TTS). See Twilio's Voice and Conversation Relay pricing pages.
* **Gemini:** per-token pricing for the text model; a voice turn is small (short history, trimmed
  tool results, `max_output_tokens=600`). Free-tier keys have daily limits.
* **Cloud Run:** billed while a call's WebSocket is open; `--min-instances 0` costs nothing idle
  (first call after idle has a cold start of a few seconds).
* **Sefaria:** free public API.

## Limitations

* Prebuilt TTS voices: the "elderly Yiddish" quality comes from the writing, not the voice.
* Speech recognition of Hebrew/Aramaic terms inside English can be shaky; `hints` help, and the
  prompt tells the model to guess the intended word.
* Hebrew uses Deepgram `nova-3-general` STT and Google `he-IL-Wavenet-D` TTS; verify on a test call that your account
  accepts this combination (an invalid combination ends the session with error 64101/64106).
* Yiddish has no native STT/TTS on Conversation Relay: Berel speaks it through the English voice in
  Latin transliteration and hears it through a German recognizer (see [Yiddish](#yiddish)). It is
  understandable, not native-sounding; loshn-koydesh words are the weakest point.
* The goodbye line plays for `END_CALL_DELAY_S` seconds before the `end` message; a long goodbye in a
  slow voice may need a larger value.
* No caller silence timer (Conversation Relay sends nothing if the caller never speaks).
* No persistence: history lives in memory for the length of the call. Run with `--session-affinity`.
* `applicationReconnect` is off: if the WebSocket drops, the call ends.
* Not a posek: for a practical halachic question Berel should send the caller to their Rav.

## License

MIT, see [LICENSE](LICENSE). Direct dependencies are permissively licensed and compatible with MIT:
FastAPI (MIT), Uvicorn (BSD-3-Clause), Starlette (BSD-3-Clause), httpx (BSD-3-Clause),
google-genai (Apache-2.0); the Twilio Voice JavaScript SDK in `static/vendor/` (Apache-2.0, its
license file is next to it); dev: pytest (MIT), pytest-asyncio (Apache-2.0). None requires the project
to use another license. Texts fetched from Sefaria at runtime carry their own licenses (shown per
version on Sefaria); this repo ships no Sefaria texts.

## Credits

* [Sefaria](https://www.sefaria.org) for the open Jewish library and its free API.
* [Twilio](https://www.twilio.com) Conversation Relay for speech, turn-taking and telephony.
* [Google Gemini](https://ai.google.dev) for the language model.

## Twilio docs used

* `<ConversationRelay>` TwiML reference: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
* WebSocket messages (setup, prompt, interrupt, dtmf, info, error, text, language, end): https://www.twilio.com/docs/voice/conversationrelay/websocket-messages
* Update configuration during a call (language switching, `lang` on tokens): https://www.twilio.com/docs/voice/conversationrelay/dynamic-configuration
* Picking a voice: https://www.twilio.com/docs/voice/conversationrelay/voice-configuration
* TTS voice list (Google Chirp3 HD, he-IL voices): https://www.twilio.com/docs/voice/twiml/say/text-speech#available-voices-and-languages
* Onboarding and WebSocket signature validation: https://www.twilio.com/docs/voice/conversationrelay/onboarding
* Webhook security (signature algorithm): https://www.twilio.com/docs/usage/webhooks/webhooks-security
* Voice JavaScript SDK (Device, Call, `volume`, `messageReceived`): https://www.twilio.com/docs/voice/sdks/javascript
* Access Tokens (Voice grant): https://www.twilio.com/docs/iam/access-tokens
* Voice SDK Call Message Events / UserDefinedMessages: https://www.twilio.com/docs/voice/sdks/call-message-events
* TwiML Apps: https://www.twilio.com/docs/usage/api/applications
* Recall.ai custom meeting agent (webpage camera, meeting audio as microphone): https://docs.recall.ai/docs/meeting-agents-build-a-custom-meeting-agent
* Gemini models: https://ai.google.dev/gemini-api/docs/models
