"""Local multilingual passage retrieval for the historical-memory domain."""

import hashlib
import json
import math
import re
from pathlib import Path


MODEL = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
POSITIVE = {
    "ritual": "Public remembrance of past events or deaths through a memorial ceremony, wreaths, a minute of silence or an anniversary.",
    "archive": "Публичное сохранение прошлого через документы, музейные экспонаты, свидетельства очевидцев, старые фотографии и цифровые архивы.",
    "heritage": "Protection, restoration and interpretation of historical monuments, sacred sites and archaeological heritage for future generations.",
    "identity": "A community or diaspora passes on inherited skills, collective traditions, identity and shared memory across generations.",
    "debate": "Спор о том, как помнить прошлые войны, депортации, государственное насилие или происхождение культурных памятников.",
    "retelling": "Восстановление и публичное представление истории людей, мест и событий в памятной выставке, ретроспективе или документальной книге.",
}
NEGATIVE = {
    "news": "Breaking news and routine current events, accidents, meetings, operations, regulatory decisions or election procedures.",
    "record": "A historical record for weather, economic activity, prices, investment or sports performance today.",
    "modern": "A contemporary festival, trade fair, product launch, current artwork or a company anniversary with no account of its past.",
    "background": "A current political or legal conflict, with a passing reference to previous events or historical background.",
}
MAX_WORDS = 170
OVERLAP = 35
TOKEN_LIMIT = 380


def passages(title, paragraphs):
    """Keep the headline and all article sections, with overlapping long sections."""
    out = [("title", title)] if title else []
    body = " ".join(paragraphs).split()
    step = MAX_WORDS - OVERLAP
    for i in range(0, len(body), step):
        prefix = title + " — " if title else ""
        out.append((f"body-{i // step + 1}", prefix + " ".join(body[i:i + MAX_WORDS])))
        if i + MAX_WORDS >= len(body):
            break
    return out


def selected_body(cache, note):
    data = json.loads((cache / f"{note['id']}.json").read_bytes())
    selector, = (value for value in data["candidates"] if value["selector"] == note["selector"])
    return selector["paragraphs"][int(note["first"]) - 1:int(note["last"])]


def model_files(model_path):
    provenance = json.loads((model_path / "model-provenance.json").read_bytes())
    expected = {"config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
                "special_tokens_map.json", "sentencepiece.bpe.model"}
    if provenance["model"] != MODEL or provenance["revision"] != REVISION or provenance["sha256"].keys() != expected:
        raise ValueError("Файлы модели не соответствуют зафиксированной версии")
    for name in sorted(expected):
        with (model_path / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != provenance["sha256"][name]:
                raise ValueError(f"Контрольный хеш модели не совпал: {name}")
    return provenance


class Encoder:
    def __init__(self, path):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.provenance = model_files(path)
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.model = AutoModel.from_pretrained(path, local_files_only=True, use_safetensors=True).eval()
        torch.set_num_threads(min(6, torch.get_num_threads()))

    def encode(self, texts):
        torch, parts = self.torch, []
        with torch.inference_mode():
            for start in range(0, len(texts), 12):
                data = self.tokenizer(texts[start:start + 12], max_length=TOKEN_LIMIT, truncation=True, padding=True,
                                      return_tensors="pt")
                states = self.model(**data).last_hidden_state
                mask = data["attention_mask"].unsqueeze(-1)
                pooled = (states * mask).sum(1) / mask.sum(1)
                parts.append(torch.nn.functional.normalize(pooled, p=2, dim=1))
        return torch.cat(parts)

    def score(self, entries):
        keys = [*POSITIVE, *NEGATIVE]
        queries = self.encode(["query: " + q for q in (*POSITIVE.values(), *NEGATIVE.values())])
        windows = [passages(title, paragraphs) for _, title, paragraphs in entries]
        ordered = [fragment for doc in windows for _, fragment in doc]
        similarity = (self.encode(["passage: " + doc for doc in ordered]) @ queries.T).tolist()
        scores, offset = {}, 0
        for (identifier, _, __), doc in zip(entries, windows):
            result = []
            for location, _ in doc:
                row = similarity[offset]
                offset += 1
                pos = max(range(len(POSITIVE)), key=row.__getitem__)
                neg = max(range(len(POSITIVE), len(keys)), key=row.__getitem__)
                result.append((row[pos] - row[neg], row[pos], keys[pos], location, keys[neg]))
            margin, cosine, query, location, contrast = max(result)
            scores[identifier] = {"margin": round(margin, 8), "cosine": round(cosine, 8), "query": query,
                                  "location": location, "contrast": contrast, "passages": len(doc)}
        return scores


def fixed_budget(scores, budget):
    return set(sorted(scores, key=lambda identifier: (-scores[identifier]["margin"], identifier))[:budget])


def threshold_for_budget(scores, budget):
    ordered = sorted((value["margin"] for value in scores.values()), reverse=True)
    if not 0 < budget < len(ordered) or any(not math.isfinite(value) for value in ordered):
        raise ValueError("Нужна конечная граница между непустыми группами ранга")
    return (ordered[budget - 1] + ordered[budget]) / 2
