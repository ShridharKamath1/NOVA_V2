# NOVA V2 — Next-Generation Omnipresent Virtual Assistant
NOVA is a personal AI voice assistant powered by **Groq** and built with a **FastAPI backend** and a **React-based frontend**.
It supports AI conversations, persistent memory, multiple personas, microphone input, spoken responses, conversation management, and hands-free interaction.
The project runs locally on Windows. Its frontend uses React through browser CDN scripts and a lightweight custom Node.js server instead of Vite.

---
## 1. Technology Stack

### Backend
- Python 3.11
- FastAPI
- Uvicorn
- Groq API
- Pydantic 1.10.27
- Persistent conversation and memory storage

### Frontend
- React 18.3.1 (CDN)
- ReactDOM 18.3.1 (CDN)
- Babel Standalone
- HTML5
- CSS3
- Custom Node.js HTTP server

### Browser Features
- Web Speech API — microphone input
- SpeechSynthesis API — spoken responses
- Chrome or Edge recommended

---
## 2. Project Structure

```text
D:\NOVA_V2
│
├── backend
│   ├── .venv
│   ├── .env
│   ├── api.py
│   ├── smoke_test.py
│   ├── requirements.txt
│   └── ...
│
└── frontend
    ├── public
    │   └── nova_logo.png
    │
    ├── src
    │   ├── App.jsx
    │   └── App.css
    │
    ├── index.html
    ├── server.cjs
    └── package.json
```

The frontend currently loads React and Babel directly from CDN scripts. `server.cjs` serves the frontend files.
**Important:** Vite is not used in the current working setup. Do not use `npm run dev` to start the frontend.

---
## 3. Initial Backend Setup

Open Windows PowerShell:

```powershell
cd D:\NOVA_V2\backend
```

Create the virtual environment:

```powershell
python -m venv .venv
```

Upgrade pip:

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
```

Install the compatible Pydantic version:

```powershell
.\.venv\Scripts\python.exe -m pip install --no-binary pydantic "pydantic==1.10.27"
```

Install the remaining dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Configure the environment:

```powershell
copy .env.example .env
notepad .env
```

Add your Groq API key:

```env
GROQ_API_KEY=your_groq_api_key
```

Save the file.

Keep API keys private. Never put the Groq API key in frontend code or commit the `.env` file to a public repository.

---
## 4. Starting NOVA

You need **two PowerShell windows**.

### Window 1 — Backend

```powershell
cd D:\NOVA_V2\backend
.\.venv\Scripts\python.exe -m uvicorn api:app --reload --port 8000
```

Backend address:

- API: http://127.0.0.1:8000
- API documentation: http://127.0.0.1:8000/docs

Keep this window open.

### Window 2 — Frontend

```powershell
cd D:\NOVA_V2\frontend
node .\server.cjs
```

Frontend address:

http://127.0.0.1:5173

Open the address in **Google Chrome or Microsoft Edge**.

Keep this window open too.

Closing either PowerShell window stops its corresponding server. It does not delete the project or its saved data.

---

## 5. Implemented Features
### AI Conversation
- Groq-powered AI responses.
- Streaming responses through the backend.
- Natural conversational interaction.
- Friendly handling of API, network, and authentication errors.
- Calculation tool support.

### Voice Interaction
- Microphone input using browser speech recognition.
- Spoken AI responses using browser SpeechSynthesis.
- Hands-free mode: NOVA automatically listens again after speaking.
- Browser-native speech output, without requiring ElevenLabs.

### Persistent Memory
- NOVA can remember user-provided facts.
- Previously saved information can be recalled in later conversations.
- Memory persists beyond individual chats.

### Conversation Management
- Create new conversations.
- Maintain conversation history.
- Restore conversations after refreshing the browser.
- Rename conversations.
- Delete conversations.

### Personas
NOVA supports four selectable personas:

1. Friendly
2. Professional
3. Tutor
4. Witty

The selected persona changes the assistant's response style.

### Interface
- Dark minimalist interface.
- Custom NOVA logo.
- Chat-based layout.
- Online/offline backend status.
- Responsive layout and mobile menu support.

---

## 6. Testing Checklist
The following features have been tested successfully in the current setup:

- [x] Frontend loads successfully.
- [x] Backend connects and displays Online status.
- [x] Groq generates AI responses.
- [x] Microphone captures speech.
- [x] Speech is converted into text.
- [x] NOVA speaks its responses.
- [x] Hands-free mode automatically listens again.
- [x] NOVA remembers and recalls user-provided facts.
- [x] Conversation history survives browser refresh.
- [x] Persona switching works.
- [x] Conversation renaming works.
- [x] Conversation deletion works.

Example tests:

**Calculation**
```text
Calculate 125 × 48
```
Expected result: 6000.

**Memory**
```text
Remember that my favourite programming language is Python.
```

Then start a new chat:

```text
What is my favourite programming language?
```

Expected response: Python.

**Persona**
Switch to Tutor and ask NOVA to explain a programming concept.

**Hands-free**
Enable hands-free mode, speak a question, and verify that NOVA speaks and starts listening again.

---
## 7. Important Technical Decisions

### Why we moved away from Vite

The original frontend used Vite and local npm dependencies. However, Windows Application Control blocked native `.node` modules used by the frontend build tools.
Attempts involving alternative bundlers and WebAssembly builds did not produce a reliable setup.
We therefore switched to:
- React 18 through CDN.
- ReactDOM through CDN.
- Babel Standalone for JSX transformation.
- A custom Node.js HTTP server (`server.cjs`).

This allows the frontend to run without relying on the blocked native bundler components.

### Why we use browser speech

The current implementation uses browser-native speech APIs:

- `SpeechRecognition` / `webkitSpeechRecognition` for microphone input.
- `speechSynthesis` for spoken responses.

This removes the need for ElevenLabs TTS and native audio dependencies in the frontend.

### Backend compatibility

Pydantic is pinned to version `1.10.27`, with FastAPI `0.99.1` retained for compatibility with the working backend environment.
No Windows security settings need to be changed.

---
## 8. Important Notes

- Start the backend before the frontend.
- Keep both PowerShell windows open while using NOVA.
- Use Chrome or Edge for the best speech support.
- Microphone permissions must be allowed in the browser.
- Browser speech recognition availability depends on browser support and internet connectivity.
- Browser speech synthesis uses voices installed or available through the operating system and browser.
- The backend must be running for AI conversations and memory operations.
- Keep `.env` private.
- Do not modify Windows Application Control or disable security protections to make the project work.

---
## 9. Current Project Status

**NOVA V2 is running locally.**

The backend, frontend, Groq integration, voice input/output, memory, personas, conversation history, rename/delete functionality, and hands-free interaction have been tested.

The current priority is refining the interface and correcting any remaining UI issues before considering deployment.

---

**NOVA V2 — Your personal AI assistant.**