# model_finder

**Which local AI model will run comfortably on *my* computer?**

`model_finder.py` reads your hardware, searches Hugging Face for GGUF models (the format used by Ollama, LM Studio and llama.cpp), and tells you the biggest, best-quality version of each model that fits, with the exact command to get it.

- One Python file. Works on **Windows, macOS and Linux**.
- **Nothing to install.** Only the Python standard library (3.9+). No account, no API key.
- **Read-only.** It never downloads a model or installs anything. It prints suggestions, and you decide what to pull.

## Quick start

Download this repo (**Code → Download ZIP**) and unzip it, then open a terminal in that folder and run:

**Windows**

```
python model_finder.py
```

**macOS and Linux**

```
python3 model_finder.py
```

On a Mac, you can also open Terminal, type `python3` and a space, drag `model_finder.py` into the window, and press Return. If macOS offers to install the command line developer tools, accept: that is where its `python3` comes from.

Real run on a Windows PC with an AMD Radeon RX 7900 XTX (24 GB) and 32 GB RAM:

![model_finder output](docs/screenshot.png)

Text version:

```
GPU : AMD Radeon RX 7900 XTX  ->  24.0 GB
RAM : 31.1 GB    free disk: 115 GB
Budget for the model file: 20.5 GB (fully on the GPU)

Searching Hugging Face for GGUF repos (popular chat models that suit this computer) ...
 #  model                                                      quant     size       dl  trust
 1  unsloth/Qwen3.6-35B-A3B-MTP-GGUF                           Q4_K_S   19.9G  3073125  known
 2  unsloth/Qwen3.6-35B-A3B-GGUF                               Q4_K_S   19.5G  2399537  known
 3  bartowski/TheDrummer_Artemis-31B-v1.2-GGUF                 Q5_K_S   20.5G  6673459  known
 ...
To install one with Ollama (copy the line you want):
 1  ollama pull hf.co/unsloth/Qwen3.6-35B-A3B-MTP-GGUF:Q4_K_S
```

## Options

| Option | What it does |
| --- | --- |
| `--search WORD` | Only models matching a word, e.g. `--search coder`, `--search gemma`. Repeatable. |
| `--uncensored` | Only abliterated / uncensored community models. |
| `--known-only` | Only uploaders with a long public track record (bartowski, unsloth, mradermacher, ...). |
| `--top N` | How many picks to show (default 10). |
| `--headroom GB` | Memory kept free for context and overhead (default 3.5). Lower it to fit bigger models, raise it for long chats. |
| `--vram GB` / `--ram GB` | Skip auto-detection and use these numbers, e.g. to plan for a machine you don't own yet. |
| `--json FILE` | Also save the picks as JSON. |

## How it decides what "fits"

1. **GPU memory** is read with `nvidia-smi` (NVIDIA), `rocm-smi` (AMD on Linux), the Windows registry (any card on Windows, including AMD and Intel), or as ~70% of unified memory on Apple silicon Macs.
2. The **budget** is GPU memory minus headroom, so the model and its working memory stay on the GPU and run fast. With no usable GPU it falls back to half your RAM (it works, but slowly).
3. By default it searches popular **chat models of a size that suits your budget**, and leaves out speech, image and helper models. With `--search` or `--uncensored` it checks the most downloaded matches of any size.
4. For each repo it adds up the real file sizes (including split files), picks the **highest quality quantization** that fits (Q8 → Q6 → Q5 → Q4 → ...), and skips listings whose size doesn't match their label.
5. Results are ranked by trusted uploader, then model size (bigger is usually smarter), then quantization quality, then downloads.

**Quantization in one line:** Q8 is nearly full quality, Q4_K_M is the usual sweet spot, below Q3 quality drops noticeably.

## Trust and safety

- "known" means an uploader with a long public track record. "unvetted" means read the model card before you download.
- GGUF files are model weights, not programs, but only download from sources you're comfortable with.
- This tool never runs anything it finds. If a project asks you to paste `curl ... | bash` to "set up" models, read the script first.

## Requirements

Python 3.9 or newer. Ollama is optional (only for the suggested `ollama pull` commands; the same files work in LM Studio and llama.cpp).

## License

MIT
