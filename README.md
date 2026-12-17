# Deskhand

**A private AI agent for your Mac that does real office work.** Ask in plain words and it writes Word documents, builds Excel workbooks with formulas and charts, makes PowerPoint decks, answers questions about your files, and handles email and calendar.

The language model is a 4-billion-parameter Qwen3, fine-tuned for tool calling and running entirely on the Mac. There is no cloud model, API key or subscription.

![Deskhand asking for approval before it sends an email](docs/approval.png)

_The screenshot uses scripted model output and example contacts._

## What it can do

| Ask for | What happens |
|---|---|
| "Make an Excel budget for a 3-day trip, with totals and a bar chart" | A formatted workbook with live formulas and a native chart |
| "Which region sold the most in regional_sales.xlsx?" | The model writes SQL, which runs read-only against the spreadsheet |
| "Turn the action items in meeting_notes.txt into a Word document" | It reads the file, then writes a `.docx` |
| "Email the design team that the review is at 2pm" | It drafts the email, looks up the group and waits for your approval |
| "Add up the cells I've selected in Excel" | It reads the live selection from the open Excel window |

There are 31 tools in nine groups: Office files, document reading, file search, web and weather, email, calendar and reminders, to-dos, memory, and exact maths. Run `deskhand tools` for the full list.

## How it works

```mermaid
flowchart LR
    U[Chat window, terminal<br>or Mac app] --> A[Agent loop]
    A --> R[Router<br>picks up to 8 of 31 tools]
    R --> M[Qwen3-4B + LoRA<br>on the Mac's GPU]
    M -->|tool call| V[Validate arguments]
    V --> P{Approval needed?}
    P -->|no| T[Run the tool]
    P -->|yes| H[Ask the user]
    H -->|approved| T
    H -->|declined| A
    T -->|result| A
    T --> L[(Activity log)]
```

Most of the design makes a small model dependable:

- **It sees a short tool list.** Showing a small model every tool uses up context and makes choosing harder, so a keyword router (BM25) offers at most eight per request.
- **It writes content, and code handles design.** The model produces Markdown, rows or bullet points. The tools add fonts, layout, number formats and charts.
- **Errors are written for the model.** A bad SQL query comes back with the real column names, and a bad contact comes back with the saved ones, so it can correct itself.
- **Follow-up steps reuse earlier work.** The processed conversation stays in memory between steps, so only new text has to be read.
- **Repeats are caught.** If the model asks for the same action twice in one request, it runs once.

## Safety

An agent that reads your files and sends email can be tricked by text hidden in a document. Deskhand does not rely on the model noticing. The rules are ordinary code in [`policy.py`](src/deskhand/policy.py), and the model cannot change them:

- **Sending, editing and deleting always wait for approval.** The slip shows the real addresses and full text.
- **Private data does not leave quietly.** Once a chat has read your files, web searches need approval too.
- **Unknown web addresses need approval.** A link is opened automatically only if you typed it or a search returned it.
- **New files never replace old ones.** Writes go to one folder, and edited spreadsheets keep a backup of the previous version.
- **Formulas and SQL are restricted.** Spreadsheet functions that can contact a website are refused, and SQL can only read.
- **The window is local.** The server listens only on the Mac and rejects requests from other websites.

**Limits to know about:** the model is local, but web, weather, currency, dictionary and email tools send their queries to outside services. Chats are stored unencrypted in `state/`. Other programs running under your Mac account are not blocked from the local server.

## Results

<!-- results:start -->
**Single tool calls.** 200 held-out prompts that use the 28 tools from training. "Exact arguments" is strict: a reworded email subject counts as wrong.

|  | Knew whether to call | Right tool | Exact arguments |
|---|---:|---:|---:|
| Qwen3-4B, untuned | 91.5% | 91.0% | 63.0% |
| First LoRA (rank 4) | 98.0% | 97.5% | 75.5% |

_Benchmarks are still running. Missing rows and tables are added by `evals/report.py` as they finish._
<!-- results:end -->

Run on a MacBook Air (M4, 16 GB). In the job benchmark, email, calendar and the web are simulated, so nothing real is sent.

## Get started

You need a Mac with Apple silicon, Python 3.11 or later, Apple's command line tools (`xcode-select --install`), and about 15 GB of free space during setup. Microsoft Office is needed only to open the files in Office and for the two tools that read open windows.

```bash
scripts/setup.sh              # installs everything, downloads the model, builds the app
open dist/Deskhand.app        # or: .venv/bin/deskhand serve --open
```

The fine-tuned adapter is not included in this repository. Without one, Deskhand uses the untuned model. To make one, see [Training](#training).

**Email (optional).** Create a [Gmail App Password](https://myaccount.google.com/apppasswords), then run:

```bash
.venv/bin/deskhand setup-email    # tests the login, then saves it in the macOS Keychain
```

**Contacts (optional).** Edit `contacts.json`. A name maps to an address, and a group maps to a list:

```json
{ "ann": "ann@example.com", "bob": "bob@example.com", "team": ["ann", "bob"] }
```

macOS asks for permission the first time Deskhand uses Calendar, Reminders, Word or Excel.

### Commands

| Command | Purpose |
|---|---|
| `deskhand chat` | Chat in the terminal. Add `-p "..."` for a single request |
| `deskhand serve --open` | Open the chat window in a browser |
| `deskhand tools` | List every tool and whether it reads, creates or acts |
| `deskhand doctor` | Check the model, email and contacts |
| `deskhand mcp` | Share the tools with other apps |

Commands live in `.venv/bin/`. Files are saved to `~/Documents/Deskhand`.

### Connect other tools with MCP

Deskhand speaks the [Model Context Protocol](https://modelcontextprotocol.io) in both directions.

- **Add tools to Deskhand:** copy `mcp.example.json` to `mcp.json` and list your servers. Their tools need approval unless you name them in `autoApprove`.
- **Use Deskhand's tools elsewhere:** set another MCP app to run `/full/path/to/.venv/bin/deskhand mcp`. Sending and editing tools are not shared, because they depend on Deskhand's own approval window.

## Add a tool

Write a function. Its type hints become the schema the model sees, and bad arguments are rejected before your code runs.

```python
@tool(effect="create", toolset="notes", keywords="note jot write down")
def save_note(text: Annotated[str, Field(description="The note", max_length=500)]):
    """Save a short note."""
    path = new_file("Note", ".txt")
    path.write_text(text)
    return {"status": "saved", "path": str(path)}
```

`effect` is `read`, `create` or `act`. Anything marked `act` always asks the user first. Import new modules in `src/deskhand/tools/__init__.py`.

## Training

The first adapter was trained with [MLX LM](https://github.com/ml-explore/mlx-lm) on 500 tool-calling conversations covering 28 tools. They include parallel calls, multi-step chains, and cases where the right move is to answer directly or ask a question. It used LoRA at rank 4 on 16 layers for 600 iterations, and took about 3 hours 20 minutes on the MacBook Air.

```bash
.venv/bin/mlx_lm.lora --config config.yaml                                      # train (config.yaml is now rank 16)
.venv/bin/python evals/run_agentic.py --name lora-r16 --adapter <adapter folder>  # score complete jobs
.venv/bin/python evals/report.py                                                # update the tables above
```

Set `adapter_path` in `config.yaml` to a new folder first, or training will overwrite the existing adapter. To choose which adapter Deskhand uses, write its folder name in a file called `adapter.active`.

## Project layout

```
src/deskhand/
  agent.py        agent loop, context budget, approvals
  engine.py       MLX model worker and prompt cache
  router.py       chooses which tools to offer
  policy.py       decides what needs approval
  registry.py     turns Python functions into validated tools
  mcp_bridge.py   MCP client and server
  api.py, web/    local server and chat window
  tools/          the 31 tools
macos/            native Mac app (Swift)
evals/            benchmarks and report generator
tests/            automated tests
legacy/           the original single-file agent
```

```bash
.venv/bin/python -m pytest    # uses temporary folders; never sends email or opens apps
.venv/bin/ruff check .
```

## Known limits

- A 4B model makes mistakes. Check figures and wording before you rely on them.
- It writes complete documents but cannot edit an existing Word or PowerPoint file.
- Scanned PDFs are not supported, because there is no text recognition.
- `Deskhand.app` starts the agent from this project folder, so it is not a standalone download.

## Credits

Built on [Qwen3-4B](https://huggingface.co/Qwen/Qwen3-4B) (Apache 2.0) and [MLX](https://github.com/ml-explore/mlx).
