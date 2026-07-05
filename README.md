# jobfinder

A Claude Code plugin that grounds Claude with your **resume/CV** and helps you
find a job in **Australia** — searching real job APIs, ranking listings against
your background, tailoring applications, and tracking your pipeline.

Geolocked to Australia: sources are Australian, salaries are AUD, and the search
skills won't wander to other countries.

## What it does

| Command | What it does |
|---|---|
| `/jobfinder:setup` | One-time setup: store your Adzuna API key, verify each source is reachable. |
| `/jobfinder:profile <files>` | Ingest your resume/CV/other docs (PDF, DOCX, MD, TXT) into a structured profile that grounds everything else. |
| `/jobfinder:search <query>` | Search Australian jobs and rank them 0–100 against your profile. |
| `/jobfinder:tailor <job-id>` | Draft a cover letter + resume tweaks for a specific listing (no fabrication). |
| `/jobfinder:apply <job-id>` | Apply the hybrid way: an email application drafted into your Gmail (resume attached) when the ad takes email, or a ready-to-submit pack (link + clipboard cover letter + prepared answers) for form-only jobs. You always press the final Send/Submit. |
| `/jobfinder:track <...>` | Save jobs and move them through saved → applied → interviewing → offer. |
| `/jobfinder:alerts <...>` | Save recurring searches; a run shows only newly-posted matches. |

**"RAG" without embeddings.** Your parsed profile (`profile.md`) is loaded into
Claude's context, and Claude scores each fetched listing against it directly — no
vector store to run, which is more than enough at the scale of a personal job
hunt.

## Requirements

- [uv](https://docs.astral.sh/uv/) — the Python scripts declare their own
  dependencies inline (PEP 723), so `uv run` handles everything; no venv, no
  `pip install`.
- A free [Adzuna API account](https://developer.adzuna.com/) (App ID + App Key).

## Install

```
/plugin marketplace add Mooshieblob1/jobfinder-rag
/plugin install jobfinder@mooshieblob
```

Or run it locally from a clone for development:

```
claude --plugin-dir /path/to/jobfinder-rag
```

## Quick start

```
/jobfinder:setup                              # add your Adzuna key, verify sources
/jobfinder:profile ~/Documents/resume.pdf     # ground Claude with your background
/jobfinder:search devops engineer Brisbane    # search + ranked matches
/jobfinder:track save adzuna:12345            # save one you like
/jobfinder:tailor adzuna:12345                # cover letter + resume tweaks
/jobfinder:alerts save devops devops Brisbane # save a recurring alert
/jobfinder:alerts run                         # later: only new matches
```

## Job sources

- **Adzuna** (primary) — Australian job index via the official developer API.
  Requires the free App ID / App Key you add during setup. Salaries are AUD.
- **Workforce Australia** (best-effort secondary) — the Australian Government job
  board. It has **no official public search API**, so this uses the site's
  unauthenticated internal endpoint. It's undocumented and may change without
  notice, so it's **fail-soft**: if it errors, searches quietly continue on
  Adzuna alone. Disable it any time with
  `configure.py --set-source wfa off`.

## Where your data lives

Everything is stored **locally**, in `~/.jobfinder/` — never in this repo:

```
~/.jobfinder/
├── config.json          # your API keys (chmod 600) + defaults
├── profile/             # extracted docs, profile.json, profile.md (the grounding)
├── jobfinder.db         # SQLite: seen jobs, pipeline, saved searches
└── applications/        # per-job cover letters + resume tweaks
```

**Privacy:** your career documents and API keys stay on your machine. Nothing is
committed to git, and the keys are only ever read by the plugin's own scripts.
Prefer not to keep keys in a file? Set `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` as
environment variables instead — they override `config.json`.

## Development

```
claude plugin validate .        # validate manifest + structure
tests/smoke.sh                  # end-to-end test (offline parts always run;
                                # set ADZUNA_APP_ID/APP_KEY for the live parts)
```

The smoke test uses an isolated temporary `JOBFINDER_HOME`, so it never touches
your real profile or pipeline.

## License

MIT — see [LICENSE](LICENSE).
