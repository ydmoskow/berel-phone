# Berel Phone

**Call a chavrusa.** Berel Phone is a voice-first Torah learning partner you reach with an ordinary
phone call. "Berel" is an elderly Flatbush talmid chacham: warm, sharp, a little Yiddish in his
English, and strict about sources. He looks things up in the [Sefaria](https://www.sefaria.org)
library mid-call and only cites what he actually fetched.

Built for the **Twilio Voice AI Hackathon, Track 2: Voice-First NPC**. Berel is a character you
can only meet by voice: no app, no screen, just dial and learn.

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
    S-->>T: <Connect><ConversationRelay url="wss://.../ws"> + <Language en-US/he-IL>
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
| `<Language>` elements | `twiml.py` | `en-US` (Google Chirp3 HD Charon + Deepgram) and `he-IL` (Google `he-IL-Wavenet-D` + Google STT `long`) |
| `setup` | `session.py` | stores `callSid` |
| `prompt` | `session.py` | handled when `last` is true; starts a streamed reply |
| `interrupt` | `session.py` | cancels the reply task; history keeps only `utteranceUntilInterrupt` |
| `dtmf` | `session.py` | `2` switches to Hebrew, `1` to English |
| `error` / `info` | `session.py` | logged |
| outbound `text` | `session.py` | tokens streamed as they come; `last: true` closes each talk cycle; `lang` on the first token of a reply picks the reply language |
| outbound `language` | `session.py` | `{"type":"language","ttsLanguage":"he-IL","transcriptionLanguage":"he-IL"}` when the caller presses 2 or Gemini calls `switch_language` |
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
  is the other male option). STT for Hebrew uses Google's `long` model.
* Any voice Twilio lists can be swapped in through env vars (`TTS_PROVIDER`, `VOICE`, `HE_VOICE`, ...),
  including ElevenLabs voice IDs (append `-v4` as Twilio recommends).

### Language handling

* The call starts in English. Both `en-US` and `he-IL` are declared with `<Language>` so they can be
  switched to mid-call (Twilio requires a language to be configured before you switch to it or tag
  tokens with it).
* **Keypad:** press **2** for Hebrew, **1** for English (works even while Berel is talking).
* **By voice:** Gemini has a `switch_language` tool; when the caller asks for Hebrew it calls it and
  the server sends the docs' `language` message, switching both TTS and STT.
* **Per reply:** the server looks at the first sentence of each reply. A Hebrew reply is tagged
  `lang: "he-IL"` on its first token (and keeps its Hebrew letters); an English reply has any stray
  Hebrew letters and markdown stripped, so the TTS never reads Hebrew in an Israeli accent or
  pronounces asterisks. Berel transliterates quotes in Ashkenazi pronunciation instead
  ("Bereishis boro Elokim...").
* Automatic language detection (`multi`) needs Deepgram STT and ElevenLabs TTS and Hebrew is not in
  the documented defaults, so it is not used.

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

Ashkenazi titles from the caller or the model (Kesubos, Brachos, Bereishis, Tosfos...) are mapped to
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
interrupt cancelling generation and trimming history, DTMF/tool language switching, goodbye -> `end`,
signature validation (including Twilio's published example vector) on `/twiml` and on the WebSocket
handshake, and Gemini history handling with function calls.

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
* Hebrew STT/TTS uses Google (`long`, `he-IL-Wavenet-D`); verify on a test call that your account
  accepts this combination (an invalid combination ends the session with error 64101/64106).
* The goodbye line plays for `END_CALL_DELAY_S` seconds before the `end` message; a long goodbye in a
  slow voice may need a larger value.
* No caller silence timer (Conversation Relay sends nothing if the caller never speaks).
* No persistence: history lives in memory for the length of the call. Run with `--session-affinity`.
* `applicationReconnect` is off: if the WebSocket drops, the call ends.
* Not a posek: for a practical halachic question Berel should send the caller to their Rav.

## License

MIT, see [LICENSE](LICENSE). Direct dependencies are permissively licensed and compatible with MIT:
FastAPI (MIT), Uvicorn (BSD-3-Clause), Starlette (BSD-3-Clause), httpx (BSD-3-Clause),
google-genai (Apache-2.0); dev: pytest (MIT), pytest-asyncio (Apache-2.0). None requires the project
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
* Gemini models: https://ai.google.dev/gemini-api/docs/models
