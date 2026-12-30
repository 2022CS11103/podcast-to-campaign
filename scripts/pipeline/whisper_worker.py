"""
Isolated Whisper process. Import nothing else first — MKL crashes when
faster-whisper shares a process with FastAPI/numpy/Gemini.

One-shot:  python whisper_worker.py audio.wav
Server:    python whisper_worker.py --serve
           stdin  = JSON line {"wav": "path"}
           stdout = JSON line [segments]
"""
import os
import sys
import json
import wave

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")

from faster_whisper import WhisperModel


_models = {}


def _model(name=None):
    """Models stay loaded: a quick one for long sources, a careful one for clips."""
    name = name or MODEL_NAME
    if name not in _models:
        _models[name] = load_model(name)
    return _models[name]


def _cpu_threads():
    count = os.cpu_count() or 4
    return max(2, min(8, count))


# tiny.en mangles names and numbers and cannot hear anything but English, and
# every later step reads this text. "base" is multilingual. For Hinglish or
# noisy audio set WHISPER_MODEL=small (about 3x slower on CPU).
MODEL_NAME = os.environ.get("WHISPER_MODEL") or "base"
LANGUAGE = (os.environ.get("WHISPER_LANGUAGE") or "").strip() or None
_locked_language = None
# Audio is split at silences and several pieces are decoded together.
# 1 turns this off.
BATCH_SIZE = max(1, int(os.environ.get("WHISPER_BATCH") or 8))
# "cuda" needs an NVIDIA card with CUDA libraries installed.
DEVICE = (os.environ.get("WHISPER_DEVICE") or "cpu").strip().lower()
_batched = {}


def load_model(name=None):
    name = name or MODEL_NAME
    threads = _cpu_threads()
    os.environ["OMP_NUM_THREADS"] = str(threads)
    os.environ["MKL_NUM_THREADS"] = str(threads)
    if DEVICE == "cuda":
        try:
            return WhisperModel(name, device="cuda", compute_type="float16")
        except Exception as exc:
            print(f"GPU unavailable, using CPU: {exc}", file=sys.stderr, flush=True)
    # Isolated worker: int8 + SIMD is safe here. GENERIC+float32 was ~2x slower
    # than the audio itself on a 8-minute scan.
    try:
        return WhisperModel(
            name,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            num_workers=1,
        )
    except Exception:
        return WhisperModel(
            name,
            device="cpu",
            compute_type="float32",
            cpu_threads=threads,
            num_workers=1,
        )


def read_audio(path):
    """16 kHz mono samples, read directly.

    faster-whisper opens files through PyAV, and newer PyAV releases reject an
    option it passes ("unexpected keyword argument 'metadata_errors'"). Our wav
    files are already in the right format, so skip that step entirely.
    """
    try:
        with wave.open(str(path), "rb") as src:
            if (src.getframerate(), src.getnchannels(), src.getsampwidth()) != (16000, 1, 2):
                return path
            import numpy as np

            return np.frombuffer(src.readframes(src.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    except (OSError, EOFError, wave.Error):
        return path


def transcribe_wav(model, wav, word_timestamps=False):
    """Batched when possible. Any batching problem falls back to one-by-one."""
    global _batched
    wav = read_audio(wav)
    if BATCH_SIZE > 1 and _batched is not None:
        try:
            if id(model) not in _batched:
                from faster_whisper import BatchedInferencePipeline

                _batched[id(model)] = BatchedInferencePipeline(model=model)
            return _transcribe(_batched[id(model)], wav, word_timestamps, batch_size=BATCH_SIZE, without_timestamps=False)
        except Exception as exc:
            print(f"batched decoding failed, continuing without it: {exc}", file=sys.stderr, flush=True)
            _batched = None
    return _transcribe(model, wav, word_timestamps)


def _transcribe(model, wav, word_timestamps, **extra):
    global _locked_language
    # Detect once, then hold: re-detecting per minute flips language on a laugh.
    segments_iter, info = model.transcribe(
        wav,
        language=LANGUAGE or _locked_language,
        beam_size=1,
        vad_filter=True,
        word_timestamps=bool(word_timestamps),
        condition_on_previous_text=False,
        **extra,
    )
    if not LANGUAGE and not _locked_language and getattr(info, "language_probability", 0) >= 0.75:
        _locked_language = info.language
    out = []
    for seg in segments_iter:
        text = (seg.text or "").strip()
        if not text:
            continue
        words = []
        for word in getattr(seg, "words", None) or []:
            token = (getattr(word, "word", "") or "").strip()
            if not token:
                continue
            words.append({
                "word": token,
                "start": round(float(word.start), 2),
                "end": round(float(word.end), 2),
            })
        out.append({
            "start": round(float(seg.start), 2),
            "end": round(float(seg.end), 2),
            "text": text,
            "words": words,
        })
    return out


def serve():
    for raw in sys.stdin:
        line = (raw or "").strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"error": "bad json"}), flush=True)
            continue
        if payload.get("stop"):
            break
        wav = payload.get("wav")
        if not wav:
            print(json.dumps({"error": "missing wav"}), flush=True)
            continue
        try:
            print(
                json.dumps(transcribe_wav(_model(payload.get("model")), wav, payload.get("words"))),
                flush=True,
            )
        except Exception as exc:
            print(json.dumps({"error": str(exc)[-500:]}), flush=True)


def main():
    if len(sys.argv) < 2:
        print("usage: whisper_worker.py <audio.wav|--serve>", file=sys.stderr)
        sys.exit(2)

    model = _model()
    if sys.argv[1] == "--serve":
        serve()
        return

    json.dump(transcribe_wav(model, sys.argv[1]), sys.stdout)


if __name__ == "__main__":
    main()
