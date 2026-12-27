# Platform learning (GitHub, Codeberg, GitLab, Hugging Face, koi bhi Git URL) — PC par chalane ke steps

## Ek baar ka setup (PowerShell, project folder me)

```powershell
git fetch origin
git switch platform-learning
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt pytest pytest-asyncio
```

Linux/macOS par activate command: `source .venv/bin/activate`

## Seekhna (kuch execute nahi hota)

```powershell
python -m core.platform_learning --query "agent memory" --limit 2
```

Kisi bhi public repo se (Bitbucket, SourceForge ya khud ka Git server bhi). PC par
Git install hona chahiye:

```powershell
python -m core.platform_learning --url https://bitbucket.org/owner/repo
```

Live session me: `/platform agent memory` ya `/platform https://codeberg.org/owner/repo`

Koi model ya AI API use nahi hoti. Pika ka apna extractor code se facts banata hai
(`data/pika_native_engineering_knowledge.json`). Ye observations hain, verified
knowledge nahi.

## Sandbox me chalana (Docker Desktop chahiye)

```powershell
docker build -f sandbox/pc/Dockerfile -t pika-pc-sandbox .
$env:PIKA_PC_SANDBOX_IMAGE_ID = docker image inspect pika-pc-sandbox --format "{{.Id}}"
python -m core.platform_learning --query "agent memory" --try-run 3
```

Trial me network band hai aur sirf wahi ek file container me jati hai, isliye
dependency wali files ImportError dengi. Result `data/pika_platform_trials.jsonl`
me likha jata hai. Clean exit ka matlab "code sahi hai" nahi hai.

## Lagatar chalana

```powershell
python -m core.platform_learning --query "agent memory" --query "self improvement" --daemon --interval-hours 6
```

`HF_TOKEN` (ya `HUGGINGFACE_API_KEY`) environment me ho to Hugging Face rate
limit behtar milti hai; public repos ke liye zaroori nahi.
