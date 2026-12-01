"""Single-client loopback chat endpoint for the frozen Phase 3G checkpoint."""
import argparse
from contextlib import nullcontext
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

ALIAS = "qwen3-4b-grpo"
ADAPTER = "ecbd2c83f9e72fe5abb041bcf8c7750b78a65712e864c7ed2f1ee5eab930fd62"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--with-base", action="store_true", help="Also offer the frozen base with adapters disabled")
    args = parser.parse_args()
    aliases = {ALIAS, "qwen3-4b-base"} if args.with_base else {ALIAS}
    root = Path.cwd()
    manifest = json.loads((root / "phase2_model.json").read_bytes())
    for path, expected in [(root / "base" / f, h) for f, h in manifest["weight_sha256"].items()] + [
        (root / "adapter/adapter_model.safetensors", ADAPTER)
    ]:
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"weight mismatch: {path.name}")
    tok = AutoTokenizer.from_pretrained(root / "base", local_files_only=True)
    base = AutoModelForCausalLM.from_pretrained(root / "base", dtype=torch.bfloat16,
                                                device_map={"": "cuda:0"}, local_files_only=True)
    model = PeftModel.from_pretrained(base, root / "adapter", adapter_name=ALIAS, local_files_only=True).eval()
    model.set_adapter(ALIAS)
    if model.active_adapters != [ALIAS]:
        raise ValueError("adapter activation failed")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self.send_error(404)
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 100000:
                    raise ValueError()
                body = json.loads(self.rfile.read(size))
                if body["model"] not in aliases or not 1 <= body["max_tokens"] <= 128:
                    raise ValueError()
                text = tok.apply_chat_template(body["messages"], tools=body["tools"], tokenize=False,
                                               add_generation_prompt=True, enable_thinking=False)
                in_ids = tok(text, add_special_tokens=False, return_tensors="pt").input_ids.to("cuda")
                adapter_context = model.disable_adapter() if body["model"] == "qwen3-4b-base" else nullcontext()
                with torch.inference_mode(), adapter_context:
                    ids = model.generate(in_ids, attention_mask=torch.ones_like(in_ids),
                                         max_new_tokens=body["max_tokens"], do_sample=False,
                                         pad_token_id=tok.eos_token_id)[0, in_ids.shape[1]:].tolist()
                count = len(ids)
                eos = model.generation_config.eos_token_id
                stopped = bool(ids and ids[-1] in (eos if isinstance(eos, list) else [eos]))
                content = tok.decode(ids[:-1] if stopped else ids, skip_special_tokens=False)
                payload = json.dumps(dict(model=body["model"], choices=[dict(finish_reason="stop" if stopped else "length",
                    message=dict(role="assistant", content=content))], usage=dict(prompt_tokens=in_ids.shape[1],
                    completion_tokens=count, total_tokens=in_ids.shape[1] + count))).encode()
            except Exception as exc:
                print(type(exc).__name__, flush=True)
                return self.send_error(500)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print("READY", ALIAS, ADAPTER, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
