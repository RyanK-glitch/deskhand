"""Runs the language model on Apple silicon with MLX."""

import queue
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class Stats:
    prompt_tokens: int = 0
    reused_tokens: int = 0
    new_tokens: int = 0
    first_token_s: float = 0.0
    tokens_per_s: float = 0.0


class Engine(Protocol):
    name: str
    last: Stats

    def stream(self, messages: list[dict], tools: list[dict] | None, max_tokens: int,
               stop: threading.Event) -> Iterator[str]: ...

    def count(self, messages: list[dict], tools: list[dict] | None) -> int: ...


class MLXEngine:
    """One worker thread owns the model, because MLX GPU streams belong to the thread that made them.

    The key-value cache from the previous call is kept. Each agent step repeats the whole
    conversation plus a little more, so only the new part has to be processed.
    """

    def __init__(self, model: Path, adapter: Path | None = None):
        self.model_path, self.adapter_path = model, adapter
        self.name = model.name + (f" + {adapter.name}" if adapter else "")
        self.last = Stats()
        self.error: str | None = None
        self.ready = threading.Event()
        self._jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._work, daemon=True, name="mlx").start()

    def _work(self):
        try:
            from mlx_lm import load
            self._model, self._tok = load(str(self.model_path),
                                          adapter_path=str(self.adapter_path) if self.adapter_path else None)
            self._cache, self._cached = None, []
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
        self.ready.set()
        while not self.error:
            job, out = self._jobs.get()
            try:
                job(out)
            except Exception as e:
                self._cache, self._cached = None, []
                out.put(e)
            out.put(None)

    def _wait(self):
        self.ready.wait()
        if self.error:
            raise RuntimeError(f"the model could not be loaded from {self.model_path}: {self.error}")

    def _encode(self, messages, tools) -> list[int]:
        return self._tok.apply_chat_template(messages, tools=tools, add_generation_prompt=True,
                                             enable_thinking=False, tokenize=True, return_dict=False)

    def count(self, messages, tools=None) -> int:
        self._wait()
        return len(self._encode(messages, tools))

    def _generate(self, prompt: list[int], max_tokens: int, stop: threading.Event, out: queue.Queue):
        from mlx_lm import stream_generate
        from mlx_lm.models.cache import make_prompt_cache, trim_prompt_cache

        shared = 0
        for a, b in zip(prompt[:-1], self._cached, strict=False):  # always leave one token to process
            if a != b:
                break
            shared += 1
        if self._cache is None or trim_prompt_cache(self._cache, len(self._cached) - shared) != len(
                self._cached) - shared:
            self._cache, shared = make_prompt_cache(self._model), 0
        start, first, made = time.perf_counter(), None, []
        try:
            for r in stream_generate(self._model, self._tok, prompt[shared:], max_tokens=max_tokens,
                                     prompt_cache=self._cache):
                first = first or time.perf_counter()
                made.append(r.token)
                if r.text:
                    out.put(r.text)
                if stop.is_set():
                    break
        finally:
            self._cached = (prompt + made)[: self._cache[0].offset]
        end = time.perf_counter()
        self.last = Stats(len(prompt), shared, len(made), round((first or end) - start, 2),
                          round(len(made) / max(end - (first or end), 1e-6), 1) if len(made) > 1 else 0.0)

    def stream(self, messages, tools, max_tokens, stop):
        self._wait()
        prompt, out = self._encode(messages, tools), queue.Queue()
        self._jobs.put((lambda q: self._generate(prompt, max_tokens, stop, q), out))
        while (item := out.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item


class ScriptedEngine:
    """Replays fixed outputs, so the agent can be tested without a model."""

    def __init__(self, outputs: list[str]):
        self.name, self.last, self.outputs, self.prompts = "scripted", Stats(), list(outputs), []

    def stream(self, messages, tools, max_tokens, stop):
        self.prompts.append({"messages": [dict(m) for m in messages], "tools": tools})
        text = self.outputs.pop(0)
        for i in range(0, len(text), 7):
            yield text[i : i + 7]

    def count(self, messages, tools=None):
        return sum(len(str(m)) for m in messages) // 4
