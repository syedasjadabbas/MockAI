<div align="center">

<img src="docs/images/banner.png" alt="MockAI: AI-Powered Career Interview Coach" width="100%">

<br><br>

![React](https://img.shields.io/badge/React_18-20232A?style=for-the-badge&logo=react&logoColor=61DAFB)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)
![MongoDB](https://img.shields.io/badge/MongoDB-47A248?style=for-the-badge&logo=mongodb&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-06B6D4?style=for-the-badge&logo=tailwindcss&logoColor=white)

**MockAI is a web app for practising job interviews. It looks at what you say, how you say it and how you come across on camera, then explains every score.**

Final Year Project · BS Computer Science · COMSATS University Islamabad, Lahore Campus

[Screenshots](#screenshots) · [Features](#features) · [Architecture](#architecture) · [Scoring](#how-scoring-works) · [Getting started](#getting-started) · [Testing](#testing) · [Team](#team)

</div>

---

## Overview

Most students practise for interviews without structured feedback. MockAI lets a candidate describe the job they want, answer realistic questions by video, voice or text, and get a report that shows where each score came from and what to work on next.

| | |
| :--- | :--- |
| **16 career fields** | From software and data to nursing, law, teaching and accounting, with at least 15 questions in each |
| **3 ways to answer** | Camera and microphone, microphone only, or typed |
| **3 signals combined** | Content 50%, speech 30%, vision 20% |
| **2 portals** | One for candidates, one for administrators |

> [!NOTE]
> MockAI is a practice tool. Its scores are automated coaching feedback, not a hiring decision.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/landing.jpg" alt="Landing page"><p align="center"><b>Landing page</b></p></td>
    <td width="50%"><img src="docs/images/dashboard.jpg" alt="Candidate dashboard"><p align="center"><b>Candidate dashboard</b></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/goal.jpg" alt="Goal chatbot"><p align="center"><b>Goal chatbot</b></p></td>
    <td><img src="docs/images/prepare.jpg" alt="Interview preparation and consent"><p align="center"><b>Preparation and consent</b></p></td>
  </tr>
  <tr>
    <td><img src="docs/images/results.jpg" alt="Interview results"><p align="center"><b>Explained results</b></p></td>
    <td><img src="docs/images/feedback.jpg" alt="Feedback and practice plan"><p align="center"><b>Feedback and practice plan</b></p></td>
  </tr>
</table>

<details>
<summary><b>Progress tracking</b></summary>
<br>
<img src="docs/images/progress.jpg" alt="Progress tracking charts" width="100%">
</details>

A short [demo video](frontend/public/demo/mockai-demo.mp4) is also included in the repository.

## Features

### For candidates

- **Goal chatbot:** understands free text such as "I have a nursing interview next week", then suggests a field and an interview type.
- **Short interviews that change:** three questions each, easier ones first, rotated so that a new session brings new questions.
- **Flexible answers:** video, voice or text, with separate consent for the microphone and the camera.
- **Explained results:** a score for each question, the key points covered or missed, and a "Why?" for each part of the score.
- **Practice plan:** strengths, weaknesses and STAR-method suggestions based on the candidate's own answers.
- **History and progress:** score, confidence and stress over time.
- **Mentor booking:** browse mentors, book a slot and get an email confirmation. A slot that is already taken is refused.
- **Privacy controls:** recordings are encrypted at rest and can be deleted from the results page.

### For administrators

- **Dashboard:** participation, average scores, and confidence and stress distribution.
- **Question Bank:** add, edit, prioritise and archive questions and fields.
- **Interview monitoring:** transcripts and score breakdowns. Evaluation results can't be edited.
- **Management:** candidates, mentors, time slots and admin accounts.
- **Oversight:** an audit log of admin actions, and CSV export.

## Architecture

```mermaid
flowchart TB
    U["Candidate and admin<br/>web browser"] --> F["React web app<br/>Vite, Tailwind CSS"]
    F -->|"REST API with JWT"| B["FastAPI backend<br/>auth, interviews, admin"]
    B <--> DB[("MongoDB")]
    B --> S["Encrypted media storage"]
    B --> E["Gmail SMTP<br/>codes and booking emails"]
    B --> W["Evaluation worker"]
    S --> W

    subgraph AI["AI engine"]
        M["FFmpeg<br/>audio and video conversion"]
        A["Speech to text<br/>Google Speech"]
        N["Content<br/>DistilBERT and BERT-CoLA"]
        D["Delivery<br/>pace, pauses, fillers"]
        V["Vision<br/>YuNet, DeepFace, FERPlus, MediaPipe"]
        X["Multimodal fusion<br/>50 / 30 / 20"]
        M --> A
        A --> N
        A --> D
        M --> D
        M --> V
        N --> X
        D --> X
        V --> X
    end

    W --> M
    X --> R["Scores, insights and feedback"]
    R --> DB

    classDef accent fill:#FF6B35,stroke:#FF6B35,color:#111111
    class B,X accent
```

### Interview flow

```mermaid
flowchart LR
    G["1. Goal"] --> P["2. Prepare"] --> I["3. Interview"] --> C["4. Processing"] --> R["5. Results"] --> K["6. Feedback"]
    K -.->|"practise again"| G
```

Each spoken answer is analysed in the background as soon as it is uploaded, so most of the work is done before the interview ends. An interrupted evaluation is resumed automatically.

## How scoring works

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'pie1': '#FF6B35', 'pie2': '#FFA680', 'pie3': '#FFD9C7', 'pieStrokeColor': '#ffffff', 'pieOuterStrokeColor': '#ffffff', 'pieSectionTextColor': '#111111', 'pieTitleTextColor': '#808080', 'pieLegendTextColor': '#808080'}}}%%
pie showData
    title Question score when all three signals are available
    "Content: what you said" : 50
    "Speech: how you said it" : 30
    "Vision: how you came across" : 20
```

**1. Each answer is scored on the signals that are available.** If a device isn't used, its weight is shared between the others:

| Answer type | Content | Speech | Vision |
| :--- | :---: | :---: | :---: |
| Video | 50% | 30% | 20% |
| Voice only | 62.5% | 37.5% | n/a |
| Typed | 100% | n/a | n/a |
| Typed, with camera | 71.4% | n/a | 28.6% |

**2. The content score has four parts:**

```text
Content = 0.40 × semantic match + 0.35 × key concepts + 0.15 × relevance + 0.10 × depth
```

**3. The overall score is an average weighted by difficulty:** easy 1.0, medium 1.25, hard 1.5. Skipped questions score zero and keep their weight.

### Fairness rules

- **Speaking comes first.** If a candidate records an answer but says nothing, content and speech score zero and the vision weight stays at 20%. Looking calm can't make up for a missing answer.
- **No invented scores.** When there isn't enough evidence, the result says "Not Assessed". Failed transcriptions are reported as failures.
- **The models are named.** Every result records which models produced it.

## Technology

| Area | Tools |
| :--- | :--- |
| **Frontend** | React 18, Vite 5, React Router 6, Tailwind CSS 3, Chart.js, Framer Motion, Three.js |
| **Backend** | Python 3.11, FastAPI, Uvicorn, Pydantic |
| **Database** | MongoDB (Atlas or local), PyMongo |
| **Speech** | Google Cloud Speech-to-Text, or the free Google endpoint through SpeechRecognition |
| **Language** | DistilBERT (`multi-qa-distilbert-cos-v1`), BERT (`bert-base-uncased-CoLA`), rule-based checks |
| **Vision** | OpenCV YuNet, DeepFace, Emotion-FERPlus, MediaPipe Face Landmarker |
| **Media** | MediaRecorder API, FFmpeg |
| **Security** | JWT, bcrypt, Google Sign-In, Fernet encryption |

### AI profiles

The `AI_PROFILE` setting chooses the models. If a full model can't load, that part falls back to its lighter version and the result says so.

| Profile | Language | Grammar | Facial expression | Memory |
| :--- | :--- | :--- | :--- | :--- |
| `report` (default) | DistilBERT | BERT-CoLA and rules | DeepFace and FERPlus | About 2–3 GB |
| `lite` | MiniLM | Rules | FERPlus | For small servers |

## Getting started

### Requirements

- Python 3.11 or 3.12
- Node.js 18 or newer
- [FFmpeg](https://ffmpeg.org/download.html), available on your `PATH`
- MongoDB, running locally on port 27017 or on Atlas

### 1. Clone the repository

```bash
git clone https://github.com/syedasjadabbas/MockAI.git
cd MockAI
```

### 2. Set up the backend

Create and activate a virtual environment:

```bash
python -m venv .venv311

# Windows (PowerShell)
.venv311\Scripts\Activate.ps1

# macOS or Linux
source .venv311/bin/activate
```

Install the packages. MediaPipe goes in separately, without its dependencies, so that it doesn't add a second copy of OpenCV:

```bash
pip install -r backend/requirements-report.txt
pip install --no-deps mediapipe==1.1.1
```

Copy `backend/.env.example` to `backend/.env` and fill in the [settings](#settings). For a local database, set `MONGO_TARGET=local`.

Add the question bank, sample mentors and admin accounts to the local database:

```bash
cd backend
python sync_local_db.py --seed-only
```

Start the API:

```bash
python -m uvicorn main:app --port 8000
```

The first start downloads the AI models, so it takes longer. The API runs at `http://localhost:8000`, with interactive docs at `/docs`.

### 3. Set up the frontend

In a second terminal, copy `frontend/.env.example` to `frontend/.env`, then run:

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. The admin panel is at `/admin/login`.

### Settings

The main settings in `backend/.env` are below. [`backend/.env.example`](backend/.env.example) explains all of them.

| Setting | Purpose |
| :--- | :--- |
| `SECRET_KEY` | Signs login tokens. Use a long random value. |
| `MONGO_TARGET` | `local` or `atlas` |
| `MONGO_URI` | Connection string used for `atlas` |
| `AI_PROFILE` | `report` or `lite` |
| `SMTP_EMAIL`, `SMTP_PASSWORD` | Gmail address and app password, needed to email sign-up codes |
| `GOOGLE_CLIENT_ID` | Google Sign-In |
| `GOOGLE_APPLICATION_CREDENTIALS` | Optional Google Cloud key file. Without it, the free Google speech endpoint is used. |
| `ADMIN_BOOTSTRAP_PASSWORD` | First password for new admin accounts. Change it after logging in. |
| `MEDIA_ENCRYPTION_KEY` | Encrypts recordings. If empty, a key is derived from `SECRET_KEY`. |
| `MEDIA_RETENTION_DAYS` | Optional automatic deletion of old recordings |

> [!IMPORTANT]
> Never commit `.env` files or Google key files.

<details>
<summary><b>Copy an Atlas database to your computer</b></summary>
<br>

Useful for offline demos. It needs a network that allows port 27017:

```bash
cd backend
python sync_local_db.py --yes
```

Existing local data is first backed up to a `mockai_backup_<date>` database. Changes made locally are not copied back to Atlas.

</details>

## Testing

The automated suites cover all 36 functional requirements. In the last full recorded run, on 13 November 2026 with the `report` profile, **23 suites passed with 866 checks and no failures**. A suite for question rotation was added afterwards.

The tests use a separate `mockai_test` database, so real data isn't changed. `setup_test_db.py` copies the question bank and test fixtures into it from your existing MockAI database. Some suites also need recordings that are not in this repository.

```bash
cd backend
python setup_test_db.py          # once
python test_multimodal_fusion.py # run any suite by name
```

<details>
<summary><b>What the suites cover</b></summary>
<br>

| Area | Suites |
| :--- | :--- |
| **Full lifecycle** | `test_final_compliance_gate`, `test_system_integration_fr30_fr36`, `test_report_alignment`, `test_phase2_comprehensive` |
| **Accounts and interviews** | `test_candidate_auth_api`, `test_candidate_interview_api`, `test_qb_api`, `test_question_rotation` |
| **Speech and language** | `test_media_asr`, `test_speech_delivery`, `test_nlp_semantic` |
| **Vision** | `test_facial_analysis`, `test_face_movement`, `test_camera_conduct` |
| **Scoring and insights** | `test_multimodal_fusion`, `test_aggregate_evaluation`, `test_confidence_stress`, `test_insights_service`, `test_summary_visuals` |
| **Reliability** | `test_real_evaluation_engine`, `test_evaluation_foundation`, `test_evaluation_honesty`, `test_evaluation_recovery`, `test_answer_precompute` |

</details>

### Known limits

- **Not yet compared with human raters.** The tests show that the software works as designed, not that its scores match human judgement. A pilot study is planned, and the rating and analysis tools are ready. See the [validation plan](docs/EVALUATION_VALIDATION_PLAN.md).
- **Expression is not emotion.** The camera analysis describes visible expressions, and is less reliable in poor light or when the face is turned away.
- **English only, and online.** Speech recognition needs an internet connection.

## Security and privacy

- Passwords are hashed with bcrypt. One-time codes are stored only as hashes.
- Login tokens expire after 24 hours, and candidate and admin access are kept separate.
- Five wrong passwords in a row lock an account for 15 minutes.
- Candidates can only open their own interviews, results and bookings.
- The server rejects a recording if the candidate hasn't given consent.

## Project structure

```text
MockAI/
├── backend/
│   ├── main.py             FastAPI application
│   ├── routes/             Candidate, admin and internal endpoints
│   ├── services/           Speech, language, vision, fusion and insights
│   ├── middleware/         Candidate and admin access checks
│   ├── utils/              Tokens, email, Google Sign-In, validation
│   └── test_*.py           Automated test suites
├── frontend/
│   └── src/
│       ├── candidate/      Candidate portal
│       ├── pages/          Admin panel
│       └── components/     Shared admin components
├── docs/                   Specifications, validation plan and images
└── poster/                 Project poster and standee
```

## Documentation

- [System architecture and evaluation specification](docs/SYSTEM_ARCHITECTURE_AND_EVALUATION_SPEC.md)
- [Evaluation limits and validation plan](docs/EVALUATION_VALIDATION_PLAN.md)
- [Project poster (PDF)](poster/MockAI_poster_A4_LIGHT.pdf)

## Team

| Name | Registration | Role |
| :--- | :--- | :--- |
| **Syed Hassan Ali Kazmi** | SP23-BCS-151 | Group leader · AI, machine learning and computer vision |
| **Syed Muhammad Asjad Abbas Zaidi** | SP23-BCS-155 | Architecture, backend and full-stack integration |

**Supervisor:** Ms. Fareeha Iftikhar<br>
**Co-supervisor:** Ms. Gull Bano Anwar

Department of Computer Science, COMSATS University Islamabad, Lahore Campus<br>
Project ID SP26CS43 · Session 2023–2027

MockAI supports UN Sustainable Development Goals 4 (Quality Education), 8 (Decent Work and Economic Growth) and 9 (Industry, Innovation and Infrastructure).

---

<div align="center">
<b>Practice today, interview with confidence.</b>
</div>
