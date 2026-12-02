"""Small OPUS-MT CPU models; download pinned data files, never remote Python code."""
import hashlib
import json
from pathlib import Path
import urllib.request
import uuid


MODELS = json.loads(Path(__file__).with_name("translation_models.json").read_text(encoding="utf-8"))


def cache_namespace(source, target):
    model = MODELS.get(source + "-" + target)
    return "opus-int8-v1-" + model["revision"] if model else "mymemory-v1"


def valid_file(path, spec):
    if not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == spec["sha256"]


def download_model(root, pair, status, cancelled):
    model = MODELS[pair]
    folder = root / (pair + "-" + model["revision"][:12])
    folder.mkdir(parents=True, exist_ok=True)
    for name, spec in model["files"].items():
        if cancelled():
            raise InterruptedError("Preparación cancelada")
        path = folder / name
        if valid_file(path, spec):
            continue
        url = "https://huggingface.co/" + model["repository"] + "/resolve/" + model["revision"] + "/" + name
        temporary = path.with_name(name + "." + uuid.uuid4().hex + ".part")
        try:
            status("Descargando modelo local " + pair.upper() + "…")
            total = 0
            with urllib.request.urlopen(url, timeout=20) as response, temporary.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    if cancelled():
                        raise InterruptedError("Preparación cancelada")
                    total += len(chunk)
                    if total > spec["size"]:
                        raise ValueError("Tamaño de modelo inesperado")
                    output.write(chunk)
            if not valid_file(temporary, spec):
                raise ValueError("El modelo descargado no coincide con su firma SHA-256")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return folder


class LocalTranslator:
    def __init__(self, root, status=lambda text: None, cancelled=lambda: False):
        self.root, self.status, self.cancelled = root, status, cancelled
        self.pair = None
        self.engine = self.source = self.target = None

    def release(self):
        if self.engine:
            self.engine.unload_model()
        self.engine = self.source = self.target = None
        self.pair = None

    def translate(self, texts, source, target):
        pair = source + "-" + target
        if self.pair != pair:
            self.release()
            folder = download_model(self.root, pair, self.status, self.cancelled)
            import ctranslate2
            import sentencepiece
            self.status("Preparando traducción local " + pair.upper() + "…")
            self.source = sentencepiece.SentencePieceProcessor(model_file=str(folder / "source.spm"))
            self.target = sentencepiece.SentencePieceProcessor(model_file=str(folder / "target.spm"))
            self.engine = ctranslate2.Translator(str(folder), device="cpu", compute_type="int8",
                                                 inter_threads=1, intra_threads=2)
            self.pair = pair
        if self.cancelled():
            raise InterruptedError("Preparación cancelada")
        tokens = [self.source.encode(text, out_type=str) + ["</s>"] for text in texts]
        # Lyrics are short display phrases; refuse truncation instead of caching it.
        if any(len(line) > 512 for line in tokens):
            raise ValueError("Frase demasiado larga para el modelo local")
        results = self.engine.translate_batch(tokens, beam_size=2, max_batch_size=8,
                                              max_input_length=512, max_decoding_length=256)
        self.status("Traducción local " + pair.upper() + " · sin conexión")
        return [self.target.decode(result.hypotheses[0]) for result in results]
