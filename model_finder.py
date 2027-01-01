#!/usr/bin/env python3
"""
model_finder.py - find local AI models (GGUF, for Ollama / LM Studio / llama.cpp)
on Hugging Face that this computer can run comfortably.

What it does (and nothing else):
  1. Reads your GPU memory (NVIDIA, AMD, Apple, or Windows registry), system RAM and free disk.
  2. Searches the public Hugging Face API for popular chat models of a size that suits
     your machine (or a topic you choose).
  3. For each repo, picks the largest quantization that fits your GPU with headroom.
  4. Prints a ranked list plus the exact `ollama pull` command for each pick.

It installs nothing, runs nothing it downloads, needs no account or token,
and uses only the Python standard library. Python 3.9+.

Usage:
  python model_finder.py                 # auto-detect hardware
  python model_finder.py --vram 24       # override GPU memory (GB)
  python model_finder.py --search coder     # models matching a word
  python model_finder.py --uncensored       # abliterated / uncensored models only
  python model_finder.py --json picks.json
"""
import argparse, json, math, os, platform, re, shutil, subprocess, sys, urllib.parse, urllib.request

HF = "https://huggingface.co/api"
# Uploaders with a long public track record of GGUF conversions or abliterations.
KNOWN = {"bartowski", "mradermacher", "unsloth", "huihui-ai", "mlabonne", "lmstudio-community",
         "QuantFactory", "TheBloke", "failspy", "NousResearch", "cognitivecomputations", "DavidAU"}
# Quantizations from best to smallest; Q4_K_M is the usual sweet spot.
QUANTS = ["Q8_0", "Q6_K", "Q5_K_M", "Q5_K_S", "Q4_K_M", "Q4_K_S", "IQ4_XS", "Q3_K_M", "IQ3_M", "Q3_K_S", "IQ3_XXS", "Q2_K"]
GB = 1024 ** 3
# Rough GB per billion parameters for each quant, used to catch mislabeled or partial listings.
GB_PER_B = {"Q8_0": 1.0, "Q6_K": 0.78, "Q5_K_M": 0.68, "Q5_K_S": 0.65, "Q4_K_M": 0.57, "Q4_K_S": 0.54,
            "IQ4_XS": 0.51, "Q3_K_M": 0.46, "IQ3_M": 0.43, "Q3_K_S": 0.41, "IQ3_XXS": 0.36, "Q2_K": 0.35}

# Hugging Face task labels a chat model can carry (None = the uploader didn't set one).
CHAT_TAGS = {None, "text-generation", "image-text-to-text", "any-to-any"}


# ---------- hardware ----------
def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return ""

def gpu_vram_gb():
    """Return (vram_gb, description). Tries each vendor's own tool, then the Windows registry."""
    out = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if out.strip():
        rows = [r.split(",") for r in out.strip().splitlines()]
        return max(float(r[1]) for r in rows) / 1024, rows[0][0].strip()
    out = run(["rocm-smi", "--showmeminfo", "vram", "--json"])
    if out.strip():
        try:
            d = json.loads(out)
            tot = max(int(v.get("VRAM Total Memory (B)", 0)) for v in d.values() if isinstance(v, dict))
            if tot: return tot / GB, "AMD GPU (rocm-smi)"
        except Exception:
            pass
    if platform.system() == "Darwin":  # Apple silicon shares RAM with the GPU; ~70% is usable
        return ram_gb() * 0.70, "Apple unified memory (70% of RAM)"
    if platform.system() == "Windows":
        # Win32_VideoController caps at 4 GB, so read the 64-bit value the driver stores in the registry.
        key = r"HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*"
        ps = ("Get-ItemProperty -Path '" + key + "' -ErrorAction SilentlyContinue | ForEach-Object { "
              "$m = $_.'HardwareInformation.qwMemorySize'; "
              "if (-not $m) { $m = $_.'HardwareInformation.MemorySize'; if ($m -is [byte[]]) { $m = [BitConverter]::ToUInt32($m, 0) } }; "
              "if ($m) { [string]$_.DriverDesc + '|' + [string]$m } }")
        best = (0, "")
        for line in run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]).splitlines():
            name, sep, size = line.strip().rpartition("|")
            if sep and size.isdigit() and int(size) > best[0]:
                best = (int(size), name.strip())
        if not best[0]:  # fallback: reports at most 4 GB, but better than nothing
            out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                       "Get-CimInstance Win32_VideoController | ForEach-Object { [string]$_.Name + '|' + [string]$_.AdapterRAM }"])
            for line in out.splitlines():
                name, sep, size = line.strip().rpartition("|")
                if sep and size.isdigit() and int(size) > best[0]:
                    best = (int(size), name.strip() + " (may be under-reported; use --vram)")
        if best[0] >= 1 * GB: return best[0] / GB, best[1]
    return 0.0, "no dedicated GPU found"

def ram_gb():
    try:
        if platform.system() == "Windows":
            import ctypes
            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                            ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
            m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / GB
        if platform.system() == "Darwin":
            return int(run(["sysctl", "-n", "hw.memsize"]).strip()) / GB
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / GB
    except Exception:
        return 0.0

def free_disk_gb(path):
    try:
        return shutil.disk_usage(path).free / GB
    except Exception:
        return 0.0


# ---------- Hugging Face ----------
def hf_get(path, params=None):
    url = f"{HF}/{path}" + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "model_finder/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def size_range(budget_gb):
    """Parameter counts (billions) worth checking: from comfortable at Q8 up to a tight fit at Q4.
    Whole numbers, because Hugging Face's size filter misreads values like 8200M."""
    return max(1, int(0.4 * budget_gb / GB_PER_B["Q8_0"])), math.ceil(budget_gb / GB_PER_B["Q4_K_S"])

def is_chat(m):
    """True for models you can talk to; leaves out speech, image, video, encoder and draft (speed-up) models."""
    if {"draft-model", "speculative-decoding"} & set(m.get("tags") or []):
        return False
    return bool((m.get("gguf") or {}).get("chat_template")) and m.get("pipeline_tag") in CHAT_TAGS

def search_repos(terms, limit, budget_gb):
    seen, repos = set(), []
    for t in terms:
        q = {"filter": "gguf", "sort": "downloads", "direction": -1, "limit": limit,
             "expand[]": ["downloads", "likes", "pipeline_tag", "tags", "gguf"]}
        if t:
            q["search"] = t
            found = hf_get("models", q)
        else:  # no search word: popular chat models that suit this machine (fetch extra, some get filtered out)
            lo, hi = size_range(budget_gb)
            q.update(limit=limit * 3, num_parameters=f"min:{lo}B,max:{hi}B")
            found = [m for m in hf_get("models", q) if is_chat(m)][:limit]
        for m in found:
            if m["id"] not in seen:
                seen.add(m["id"]); repos.append(m)
    return repos

def gguf_files(repo_id):
    """Map quant name -> (bytes, split). Shards of one file (-00001-of-00003) are added together;
    an incomplete shard set or several variants of the same quant are not mixed up."""
    try:
        items = hf_get(f"models/{repo_id}/tree/main", {"recursive": "true"})
    except Exception:
        return {}
    groups = {}  # file stem -> [quant, bytes, shards_seen, shards_expected]
    for it in items:
        p = it.get("path", "")
        if not p.lower().endswith(".gguf") or any(k in p.lower() for k in ("mmproj", "mtp", "draft", "dflash", "imatrix")):
            continue
        name = p.split("/")[-1]
        q = next((q for q in QUANTS if re.search(rf"[-_.]{q}([-_.]|$)", name, re.I)), None)
        m = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", name, re.I)
        stem = name[:m.start()] if m else name
        g = groups.setdefault(stem, [q, 0, 0, int(m.group(2)) if m else 1])
        g[1] += (it.get("lfs") or {}).get("size", it.get("size", 0)); g[2] += 1
    sizes, biggest = {}, max((g[1] for g in groups.values()), default=0)
    for q, b, seen, need in groups.values():
        if not q or seen != need or b == 0:
            continue                                  # unknown quant or incomplete listing: skip rather than guess
        if b < 0.05 * biggest:
            continue                                  # a patch or helper file, not the model (even Q2 is ~9% of F32)
        if q not in sizes or b < sizes[q][0]:
            sizes[q] = (b, need > 1)                  # several variants: keep the smallest
    return sizes

def params_b(repo_id):
    m = re.search(r"(\d+(?:\.\d+)?)\s*[bB](?![a-zA-Z])", repo_id.split("/")[-1])
    return float(m.group(1)) if m else None


# ---------- choose ----------
def pick(sizes, budget_gb):
    """Largest quant whose file fits the budget. Budget already leaves room for context."""
    for q in QUANTS:
        if q in sizes and sizes[q][0] / GB <= budget_gb:
            return q, sizes[q][0] / GB, sizes[q][1]
    return None, None, None

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vram", type=float, help="GPU memory in GB (skip auto-detect)")
    ap.add_argument("--ram", type=float, help="system RAM in GB (skip auto-detect)")
    ap.add_argument("--search", action="append", help="search term (repeatable). Default: popular chat models sized for this computer")
    ap.add_argument("--uncensored", action="store_true", help="look only at abliterated / uncensored models")
    ap.add_argument("--per-term", type=int, default=40, help="repos to check per search (default 40)")
    ap.add_argument("--top", type=int, default=10, help="how many picks to show (default 10)")
    ap.add_argument("--headroom", type=float, default=3.5, help="GB kept free for context and overhead (default 3.5)")
    ap.add_argument("--known-only", action="store_true", help="only uploaders with a long track record")
    ap.add_argument("--json", help="also save the picks to this JSON file")
    a = ap.parse_args()

    vram, gpu = (a.vram, "manual") if a.vram else gpu_vram_gb()
    ram = a.ram or ram_gb()
    disk = free_disk_gb(os.path.expanduser("~"))
    print(f"GPU : {gpu}  ->  {vram:.1f} GB")
    if vram < 4 and not a.vram:
        print("      (If you do have a graphics card, rerun with --vram <GB>, e.g. --vram 24)")
    print(f"RAM : {ram:.1f} GB    free disk: {disk:.0f} GB")

    if vram >= 4:
        budget, where = vram - a.headroom, "fully on the GPU"
    else:  # CPU-only: keep half of RAM for the system
        budget, where = ram * 0.5 - a.headroom, "on the CPU (slow)"
    budget = min(budget, disk - 5)
    print(f"Budget for the model file: {budget:.1f} GB ({where})\n")
    if budget < 1.5:
        sys.exit("Not enough memory or disk for a useful model.")

    terms = a.search or (["abliterated", "uncensored"] if a.uncensored else [None])
    label = ", ".join(t for t in terms if t) or "popular chat models that suit this computer"
    print(f"Searching Hugging Face for GGUF repos ({label}) ...")
    repos = search_repos(terms, a.per_term, budget)
    if a.known_only:
        repos = [r for r in repos if r["id"].split("/")[0] in KNOWN]

    picks = []
    for i, r in enumerate(repos, 1):
        print(f"\r  checking {i}/{len(repos)}   ", end="", flush=True)
        sizes = gguf_files(r["id"])
        q, gb, split = pick(sizes, budget)
        if not q:
            continue
        named, actual = params_b(r["id"]), (r.get("gguf") or {}).get("total", 0) / 1e9
        pb = named or round(actual, 1) or None
        # Skip it if the file size matches neither the name nor the parameter count Hugging Face reports.
        sizes_b = [b for b in (named, actual) if b]
        if sizes_b and not any(0.6 <= gb / (b * GB_PER_B[q]) <= 1.6 for b in sizes_b):
            continue
        picks.append({"repo": r["id"], "quant": q, "file_gb": round(gb, 1), "params_b": pb,
                      "downloads": r.get("downloads", 0), "likes": r.get("likes", 0),
                      "known_uploader": r["id"].split("/")[0] in KNOWN, "split": split,
                      "ollama": f"ollama pull hf.co/{r['id']}:{q}"})
    print("\r" + " " * 40 + "\r", end="")

    # Rank: known uploaders first, then bigger models (smarter), then quality of quant, then downloads.
    picks.sort(key=lambda p: (p["known_uploader"], p["params_b"] or 0, -QUANTS.index(p["quant"]), p["downloads"]), reverse=True)
    picks = picks[:a.top]
    if not picks:
        sys.exit("Nothing found that fits. Try --headroom 1.5 or another --search term.")

    print(f"{'#':>2}  {'model':<58} {'quant':<7} {'size':>6}  {'dl':>7}  trust")
    for n, p in enumerate(picks, 1):
        print(f"{n:>2}  {p['repo'][:58]:<58} {p['quant']:<7} {p['file_gb']:>5.1f}G  {p['downloads']:>7}  "
              f"{'known' if p['known_uploader'] else 'unvetted'}{'  (split file)' if p['split'] else ''}")
    print("\nTo install one with Ollama (copy the line you want):")
    for n, p in enumerate(picks, 1):
        print(f"{n:>2}  {p['ollama']}")
    print("\nNotes: 'known' = uploader with a long public track record; 'unvetted' = check the model card first.\n"
          "Sizes are the download; leave the headroom for context. Nothing has been downloaded or installed.")
    if a.json:
        json.dump(picks, open(a.json, "w"), indent=2); print(f"Saved {a.json}")

if __name__ == "__main__":
    main()
