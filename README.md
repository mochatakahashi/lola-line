# Lola Line

**Scam-call practice for grandparents.** ("Lola" means grandma in Filipino.)

Phone scammers go after older adults, and they do it on the phone, where there's no time to think.
Lola Line lets people practice on that same channel: a **real phone call** with a pretend scammer.
When the scam ends, a friendly **coach** takes over the same call to explain the tricks, and a
**report card** arrives by text message.

Built for the Twilio Voice AI Hackathon (Track 2: The Voice-First NPC).

## How a practice call works

1. **The line answers in the coach's voice:** *"You're about to get a practice scam call. It's all pretend,
   so please don't share any real personal details. Say coach anytime to pause."*
2. **A pretend scammer takes over, in a different voice.** There are three scams:
   - **Fake bank fraud department:** "a suspicious transfer of forty-eight thousand pesos"… and a practice
     one-time PIN is texted to the caller's phone, just like a real one. Then the scammer asks for it.
   - **Grandchild in trouble:** a "police officer" says your grandson had an accident and needs money, and
     asks you to keep it secret from his parents.
   - **Parcel held at customs:** a package "full of cash and jewelry" will be confiscated unless you pay a fee.

   The scammer improvises, pushes harder when you hesitate, gets impatient when you go quiet, and reacts when
   you talk over it.
3. **The round ends when you resist, slip up, or ask for the coach.** If you read out the practice PIN, the
   coach cuts in immediately: *"Let's pause right there. In a real call, this is the moment the money
   disappears."*
4. **The coach explains** what you did well, which tricks were used, and the golden rule for that scam. You can
   ask questions, or try another scam on the same call.
5. **A report card arrives by text** after you hang up. Hanging up on the scammer counts as a pass, because
   it's the safest move.

## What's under the hood

```mermaid
flowchart LR
    Phone((Phone)) <--> Voice[Twilio Voice]
    Voice -- "call starts" --> TwiML["/twiml (TwiML)"]
    Voice <--> CR["ConversationRelay<br/>speech-to-text + text-to-speech"]
    CR <-- "WebSocket /ws" --> Server["Lola Line server<br/>(FastAPI, Python)"]
    Server <-- "streaming" --> AI["AI model<br/>(Groq, gpt-oss-120b)"]
    Server -- "practice PIN + report card" --> SMS[Twilio Messaging]
    Web["Website: Call me button<br/>and practice page"] --> Server
    Server -- "outbound call" --> Voice
```

- **Twilio ConversationRelay** handles speech recognition and the voices. The server speaks its WebSocket
  protocol (`setup`, `prompt`, `interrupt`, `dtmf` in; `text`, `config`, `end` out).
- **Streaming replies:** the AI's answer is sent to Twilio piece by piece while it's still being written, so
  the caller hears the first words sooner. The default model, `openai/gpt-oss-120b` on Groq, writes about
  500 tokens a second and is told to think only briefly, so the first words usually arrive in under a second.
- **Two characters, one call:** a mid-call `config` message switches the text-to-speech voice between the
  scammer and the coach.
- **Real interruptions:** when the caller talks over the AI, it stops speaking, and its memory is trimmed to
  what the caller actually heard (`utteranceUntilInterrupt`). The scammer then reacts to being cut off.
- **A safety net that doesn't wait for the AI:** spoken or typed digits are checked on every turn. If the
  caller reads out the practice PIN (even part of it, even as words like "four eight two nine"), the scam
  stops before the AI answers.
- **Hidden control tags:** the AI ends rounds by writing tags like `[[END:resisted]]`. They're filtered out of
  the speech stream, even when a tag arrives split across several pieces.
- **Silence nudges:** if the caller goes quiet, the scammer asks "Hello? Are you still there?", like a real one.
- **"Call me" button:** the line can call you (a Twilio outbound call). Useful for people outside the US, and
  for judges.
- **Practice page:** the same conversation in a browser, typed or spoken, with the report card shown on screen.
- **Locked down:** Twilio's request signature is checked on the webhooks and the WebSocket.

## Run your own Lola Line

You need:
- a free **Groq API key** (from the [Groq console](https://console.groq.com/keys); the free plan needs no card);
- a **Twilio account that has been upgraded** (ConversationRelay isn't available on trial accounts) with a
  **phone number** that can make calls.

### 1. Put the server online (Vercel, free plan)

1. Sign in at [vercel.com](https://vercel.com) with GitHub.
2. Choose **Add New → Project** and import this repository. Vercel recognizes the FastAPI app, so the
   default build settings work.
3. Under **Environment Variables**, add `AI_API_KEY` (your Groq key) and a `DEMO_PASSCODE` you choose, then
   press **Deploy**.
4. When it's live, open **Settings → Environment Variables** and add `TWILIO_ACCOUNT_SID`,
   `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` (like `+15551234567`) and `PUBLIC_URL` (your address, like
   `https://lola-line.vercel.app`). New settings only reach new deployments, so redeploy afterwards
   (**Deployments**, then **Redeploy** in the latest deployment's menu).

Vercel's free plan ends every connection after 5 minutes, so on Vercel each call wraps up by itself in
time: the practice scam stops by about 3½ minutes so the coach has time for feedback, and the coach says
goodbye at about 4½ minutes. `MAX_CALL_SECONDS` changes the limit.

**Other hosts:** any host that can run `uvicorn app.main:app` with WebSockets works. `render.yaml` sets the
app up on [Render](https://render.com) (**New → Blueprint**), but Render's free plan falls asleep after
15 minutes without visitors and needs about a minute to wake up, longer than Twilio waits for an answer.
Use a paid instance there for a phone line.

### 2. Connect Twilio

1. In the Twilio Console, go to **Voice → Settings → Privacy & Security** and accept the **Predictive and
   Generative AI/ML Features Addendum** (ConversationRelay needs it).
2. Open your phone number's settings. Under **A call comes in**, choose **Webhook**, enter
   `https://YOUR-APP.vercel.app/twiml`, and select **HTTP POST**. Use your project's main address, not the
   long address of a single deployment, which Vercel keeps behind a login.
3. To call or text numbers outside the US (for example the Philippines), turn on that country under
   **Voice → Settings → Geo permissions** and **Messaging → Settings → Geo permissions**.

### 3. Try it

Call your Twilio number, or open your Vercel address and press **Call me now**.

### Run it on your own computer

```bash
python -m venv .venv
```
```bash
.venv/bin/pip install -r requirements-dev.txt
```
```bash
cp .env.example .env
```
Fill in `.env`, then start the server and a tunnel (Twilio needs a public `https` address):
```bash
.venv/bin/uvicorn app.main:app --reload --port 8080
```
```bash
ngrok http 8080
```
Set `PUBLIC_URL` in `.env` to the ngrok address, and point your Twilio number at `https://…ngrok…/twiml`.

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\uvicorn`, and `copy` instead of `cp`.

### Tests

```bash
.venv/bin/python -m pytest
```

The tests use a fake AI and a fake Twilio, so they run offline for free.

## Settings

| Variable | What it's for |
|---|---|
| `AI_API_KEY` | Groq API key (or a key for any other service with an OpenAI-style chat API) |
| `DEMO_PASSCODE` | Passcode for the "Call me" button and the practice page |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | Twilio credentials (the token also locks the line to Twilio requests) |
| `TWILIO_PHONE_NUMBER` | Your Twilio number, like `+15551234567` |
| `PUBLIC_URL` | The server's public address, like `https://lola-line.vercel.app` (filled in automatically on Render) |
| `MAX_CALL_SECONDS` | Longest call in seconds; calls wrap up by themselves before it (default `300` on Vercel, no limit elsewhere) |
| `AI_MODEL`, `AI_BASE_URL` | Default `openai/gpt-oss-120b` at `https://api.groq.com/openai/v1` |
| `AI_REASONING_EFFORT` | How long a reasoning model thinks before answering (default `low` for gpt-oss models) |
| `SEND_SMS` | `false` to turn off texts (practice PIN and report card) |
| `RECORD_CALLS` | `true` records the calls made with the Call me button (off by default). Those calls say they're recorded, and the recordings stay in your Twilio Console until you delete them |
| `SCAMMER_VOICE`, `COACH_VOICE` | ElevenLabs voice IDs (`SCAMMER_TTS_PROVIDER` and `COACH_TTS_PROVIDER` to use Google or Amazon voices) |
| `REGION_HINT` | Local details for the characters (default: the Philippines, pesos, e-wallets) |
| `LOG_TRANSCRIPTS` | `true` to print conversations in the server log while testing (off by default) |
| `VALIDATE_TWILIO_SIGNATURE` | `false` switches off the Twilio signature check (only for debugging) |

## Privacy and safety

- **Opt-in only.** People call the line themselves, or type their own number into the "Call me" form, which
  needs the passcode. Every call starts by saying it's practice.
- **Nothing is stored.** No recordings and no saved transcripts: the conversation lives in memory only during
  the call. Speech is processed live by Twilio and the AI service (Groq by default) to run the call.
- **Recording only when you switch it on.** `RECORD_CALLS=true` (off by default) records the calls made with the
  Call me button. Those calls say they're recorded before the practice starts.
- **No real brands.** The scammer never names real banks, companies or agencies.
- **It stops when it should.** The scammer is told to break off if the person sounds upset or confused about
  whether the call is real, and the coach takes over.
- **Report cards hide numbers,** so a code someone read out never ends up in a text message.

## Project layout

```
app/
  main.py            web server: Twilio webhooks, call WebSocket, Call me button, practice page
  session.py         one practice call: scam round, interruptions, coach, nudges
  scenarios.py       the three practice scams
  prompts.py         instructions for the scammer, the coach and the report card
  detect.py          spotting leaked codes, the "coach" keyword and control tags
  llm.py             the AI (Groq, or another OpenAI-style service), streaming
  report.py          the text-message report card
  twilio_service.py  signature checks, texts and outbound calls
  static/            the website and the practice page
tests/               offline tests with a fake AI and a fake Twilio
```

## License

MIT. See [LICENSE](LICENSE).
