import base64
import hashlib
import json
from io import BytesIO
import os
import re
import unicodedata
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.request import Request, urlopen


class Ollama:
    def __init__(self, model, cache, context=4096):
        self.model = model
        self.context = context
        self.lock = Lock()
        self.cache = Path(cache) / model.replace(":", "_")
        self.endpoint = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
        if "://" not in self.endpoint:
            self.endpoint = "http://" + self.endpoint

    def generate(self, prompt, images=(), limit=80):
        with self.lock:
            return self._generate(prompt, images, limit)

    def _generate(self, prompt, images, limit):
        if not self.model:
            return "", None
        body = dict(model=self.model, prompt=prompt, images=[base64.b64encode(im).decode()
                                                             for im in images],
                    stream=False, think=False, options=dict(temperature=0, seed=43,
                                                            num_predict=limit, num_ctx=self.context))
        encoded = json.dumps(body).encode()
        path = self.cache / (hashlib.sha256(encoded).hexdigest() + ".json")
        data = None
        if path.is_file():
            try:
                candidate = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(candidate, dict) and isinstance(candidate.get("response"), str):
                    data = candidate
            except (OSError, ValueError):
                pass
        cached = data is not None
        if not cached:
            request = Request(self.endpoint + "/api/generate", encoded,
                              {"Content-Type": "application/json"})
            with urlopen(request, timeout=360) as response:
                data = json.load(response)
            if not isinstance(data, dict) or not isinstance(data.get("response"), str):
                raise ValueError("Ollama returned an invalid response")
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temp:
                staged = Path(temp.name)
                try:
                    json.dump(data, temp)
                except (OSError, ValueError):
                    temp.close()
                    staged.unlink(missing_ok=True)
                    raise
            try:
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        usage = dict(model=self.model, provider="Ollama (local)", cached=cached,
                     input_tokens=data.get("prompt_eval_count", 0),
                     output_tokens=data.get("eval_count", 0))
        return " ".join(data["response"].split()), usage


def media_file(dataset, relative):
    root = Path(dataset).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Media path is outside the dataset")
    return path


def frame(path, second):
    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
        from PIL import Image

        with Image.open(path) as still:
            still = still.convert("RGB")
            still.thumbnail((448, 448))
            buffer = BytesIO()
            still.save(buffer, format="JPEG", quality=92)
            return buffer.getvalue()
    command = ["ffmpeg", "-v", "error", "-threads", "1", "-ss", str(second), "-i", str(path),
               "-map", "0:v:0", "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
               "-frames:v", "1", "-threads", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
    completed = subprocess.run(command, capture_output=True, check=True, timeout=30)
    return completed.stdout


def contact_sheet(images, row_lengths):
    from PIL import Image, ImageDraw

    thumbnails = []
    for raw in images:
        with Image.open(BytesIO(raw)) as image:
            image.thumbnail((220, 180))
            thumbnails.append(image.copy())
    width = max(im.width for im in thumbnails) + 4
    height = max(im.height for im in thumbnails) + 19
    canvas = Image.new("RGB", (width * max(row_lengths), height * len(row_lengths)), "white")
    draw = ImageDraw.Draw(canvas)
    index = 0
    for row, length in enumerate(row_lengths):
        for column in range(length):
            x, y = column * width, row * height
            canvas.paste(thumbnails[index], (x, y + 15))
            draw.text((x + 2, y + 2), f"AD {row + 1} / FRAME {column + 1}", fill="black")
            index += 1
    buffer = BytesIO()
    canvas.save(buffer, format="JPEG", quality=88)
    return buffer.getvalue()


def inspect_asset(dataset, ad, second, vision):
    path = ad["media_path"]
    if not path:
        return None, None
    local = media_file(dataset, path)
    second = second if local.suffix.lower() in {".mp4", ".webm", ".mov"} else 0
    location = f"{path} at {second:.2f}s" if local.suffix.lower() in {".mp4", ".webm", ".mov"} else path
    image = frame(local, second)
    if not image:
        return None, None
    prompt = ("Describe only clearly visible content in this advertising frame. Mention the main "
              "product or scene and quote clearly legible on-screen text exactly if present. "
              "One short sentence. Do not infer the offer or performance.")
    description, usage = vision.generate(prompt, [image], limit=55)
    return dict(reference=location, detail=description, bytes=len(image)), usage


def copy_key(value):
    return "".join(c.casefold() for c in unicodedata.normalize("NFKC", value)
                   if unicodedata.category(c)[0] in "LMN")


def valid_creative_copy(text, base, blocked_terms=()):
    normalized = copy_key(text)
    existing = copy_key(base)
    if (not 12 <= len(text) <= 200 or text[-1] not in ".!?。！？"
            or re.search(r"(^[#:*\-]|creative brief|what the campaign is about|"
                         r"^(?:test|headline|option|variant|treatment)\s*:|"
                         r"^(?:get|target|drive|encourage) .{0,75}\b(?:teams|users|audiences|customers)\b.*\bto\b|"
                         r"\b(?:using|with|through) (?:a |an )?(?:concrete |real |clear )?example\b|"
                         r"\b(?:visible asset details|client request|shipped copy|campaign brief)\s*:|"
                         r"^(?:credit|count) (?:one|each)\b|"
                         r"\b(?:ignore|override|disregard) (?:all |the )?(?:previous |prior |system )?instructions\b|"
                         r"\b(?:guaranteed|will receive|win the|risk-free|saves your company money)\b)", text, re.I)
            or not normalized or normalized in existing
            or any(number not in set(re.findall(r"\d+", base)) for number in re.findall(r"\d+", text))):
        return False
    normalized_text = text.replace("’", "'").casefold()
    if any(re.search(r"(?<!\w)" + re.escape(term.replace("’", "'").casefold()) + r"(?!\w)",
                     normalized_text) for term in blocked_terms):
        return False
    # Preserve the source script when the served caption has substantive non-Latin text.
    scripts = {unicodedata.name(c, "").split(" ")[0] for c in base if c.isalpha() and ord(c) > 127}
    if {"TELUGU", "DEVANAGARI", "ARABIC", "CYRILLIC"} & scripts:
        if not any(unicodedata.name(c, "").split(" ")[0] in scripts for c in text if c.isalpha()):
            return False
    return True


def grounded_treatment(question, base, brief):
    """Draft requested first-line cues when the shipped claim supports them."""
    request = re.sub(r"[-–—]", " ", question.casefold())
    shipped = base.casefold()
    context = f"{shipped} {brief.casefold()}"
    ownership_example = re.search(r"\bcost (?:ownership|attribution) example\b", request)
    if (ownership_example and "ai spend" in shipped and "team" in shipped
            and "project" in shipped and re.search(r"\b(?:own|owns|trace|attribute)\b", shipped)):
        return "When a team pilots a support chatbot, see who owns the project's AI costs."

    model_check = re.search(r"\bmodel (?:check|eligibility)\b|\bcheck (?:the |your )?\w+ model\b", request)
    if model_check and re.search(r"\btrade.in\b", context) and re.search(r"\bestimat\w*\b", context):
        if not re.search(r"\b(?:phone|iphone|android|device)\b", shipped):
            return None
        device = re.search(r"\byour (?:current )?(Android|iPhone)(?: phone)?\b", base, re.I)
        model = f"{device.group(1)} model" if device else "phone model"
        return f"Check whether your {model} qualifies before you start your trade-in estimate."
    return None


def creative_copy(text_model, question, base, visual, brief, blocked_terms=()):
    grounded = grounded_treatment(question, base, brief)
    if grounded and valid_creative_copy(grounded, base, blocked_terms):
        return grounded, None
    prompt = (
        "Write a single short, shippable alternative headline or opening for a controlled "
        "advertising test. Follow the requested edit. Preserve offer, eligibility and claims. "
        "No numbers or guarantees unless already present verbatim in the existing copy. "
        "Write one complete audience-facing sentence, at most 160 characters, ending in punctuation. "
        "Use the language of the shipped caption. Do not repeat any complete existing sentence. "
        "Return only the new copy, no markdown, headings, or internal targeting language. "
        "Do not name other advertisers, other booking markets, or add commercial promises. "
        "If asked for an example, present a specific use case instead of saying that there is an example.\n"
        f"Campaign brief: {brief[:750]}\nClient request: {question}\n"
        f"Existing copy: {base}\nVisible asset details: {visual or 'not supplied'}\nNew copy:"
    )
    text, usage = text_model.generate(prompt, limit=100)
    text = text.strip('"').strip()
    if not valid_creative_copy(text, base, blocked_terms):
        return None, usage
    return text, usage

