"""Caption text from two machine transcripts.

Whisper, run on the Pi, times words precisely but mishears shouting, and
can drop a screamed line altogether or time it a second or two off. YouTube's
own auto-captions hear better but time words loosely. reconcile() keeps
whisper's timing, uses YouTube's words wherever the two disagree, adds the
words only YouTube heard where whisper heard nothing, and reports every
disagreement so the planner can settle any that are still wrong (for example
a line someone keeps repeating).
"""
import difflib
import re


def _norm(word: str) -> str:
    return re.sub(r"[^\w']", "", word.lower().replace("’", "'"))


def youtube_words(yt_words, start_s: float, duration: float) -> list[tuple[float, str]]:
    """YouTube's caption words inside the section, in section time, without
    tags such as [laughter] or [ __ ] and without speaker marks (>>)."""
    out = []
    for t, w in yt_words:
        if not start_s - 1 <= t <= start_s + duration + 1:
            continue
        w = w.replace(">>", "").strip()
        if not w or w.startswith("[") or w.endswith("]") or not _norm(w):
            continue
        out.append((round(t - start_s, 2), w))
    return out


def reconcile(words, yt, max_shift: float = 1.5, drift: float = 1.0):
    """words: [[start, end, text]] from whisper; yt: [(start, text)] from YouTube.
    Returns (merged words, disagreements as (start, end, whisper text, youtube text)).
    A word both heard but more than `drift` seconds apart takes YouTube's time
    (whisper mistimes words around screaming); words only YouTube heard are
    added at YouTube's times where whisper heard nothing (it drops screamed
    lines: "but why they got my bro?" in clip 12)."""
    if not yt or not words:
        return [list(w) for w in words], []
    a = [_norm(w[2]) for w in words]
    b = [_norm(w) for _, w in yt]
    out, diffs, missing = [], [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":  # words both heard
            for w, (t, _) in zip(words[i1:i2], yt[j1:j2]):
                if abs(t - w[0]) > drift:
                    w = [round(t, 3), round(t + min(w[1] - w[0], 0.8), 3), w[2]]
                out.append(list(w))
            continue
        if tag == "delete":  # only whisper heard them
            out += [list(w) for w in words[i1:i2]]
            continue
        if tag == "insert":  # only YouTube heard them: placed below, where whisper heard nothing
            missing.append(yt[j1:j2])
            continue
        s, e = words[i1][0], words[i2 - 1][1]
        ys, ye = yt[j1][0], yt[j2 - 1][0]
        if ys > e + max_shift or ye < s - max_shift:  # not the same moment after all
            out += [list(w) for w in words[i1:i2]]
            continue
        new = [w for _, w in yt[j1:j2]]
        step = (e - s) / len(new)
        repl = [[round(s + k * step, 3), round(s + (k + 1) * step, 3), w] for k, w in enumerate(new)]
        tail = re.match(r"^.*?([.,!?…]*)$", words[i2 - 1][2]).group(1)
        if tail and not re.search(r"[.,!?…]$", repl[-1][2]):
            repl[-1][2] += tail
        out += repl
        diffs.append((round(s, 2), round(e, 2), " ".join(w[2] for w in words[i1:i2]), " ".join(new)))
    out.sort(key=lambda w: w[0])
    for run in missing:
        placed = []
        for k, (t, w) in enumerate(run):
            e = min(run[k + 1][0] if k + 1 < len(run) else t + 0.6, t + 0.6)
            if not any(o[0] < e and o[1] > t for o in out):  # whisper heard nothing then
                placed.append([round(t, 3), round(e, 3), w])
        if placed:
            out += placed
            diffs.append((round(placed[0][0], 2), round(placed[-1][1], 2), "", " ".join(p[2] for p in placed)))
    out.sort(key=lambda w: w[0])
    for k in range(len(out) - 1):  # no word runs into the next one
        if out[k][1] > out[k + 1][0]:
            out[k][1] = round(max(out[k + 1][0], out[k][0] + 0.05), 3)
    return out, sorted(diffs)
