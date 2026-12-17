"""Optional CUDA graph for Qwen3-TTS 0.1.1's fixed-length code predictor."""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace


# Only the Qwen3-TTS-12Hz-0.6B-Base predictor call is captured. Changes to
# sampling, stopping or return options must go through Transformers instead.
_OPTIONS = dict(max_new_tokens=15, do_sample=True, top_p=1.0, top_k=50, temperature=0.9,
                return_dict_in_generate=True, output_hidden_states=True)


def batch_capacity(free_bytes: int) -> int:
    # Allow headroom for the speech decoder, long clips and other GPU users.
    free_gib = free_bytes / (1 << 30)
    for minimum, size in ((18, 16), (10, 8), (5, 4), (3, 2)):
        if free_gib >= minimum:
            return size
    return 1


def _decode(predictor, inputs, top_k, temperature):
    """Run the 15 residual codebooks. The outer generator still handles EOS."""
    import torch

    cache, tokens = None, []
    for index in range(len(predictor.lm_head)):
        # Two unpadded inputs, then one token at a time. SDPA handles causality
        # without constructing a padding mask or reading a GPU scalar on CPU.
        step = predictor(inputs_embeds=inputs if not index else None,
                         input_ids=tokens[-1] if index else None,
                         past_key_values=cache, use_cache=True, generation_steps=index,
                         attention_mask={"full_attention": None})
        cache = step.past_key_values
        scores = step.logits[:, -1, :].float() / temperature
        # Match Transformers' top-k threshold (including ties) and sampling.
        cutoff = torch.topk(scores, top_k, dim=-1).values[:, -1:]
        probs = torch.softmax(scores.masked_fill(scores < cutoff, -torch.inf), dim=-1)
        tokens.append(torch.multinomial(probs, 1))
    return torch.cat(tokens, dim=1)


class PredictorGraph:
    """One reusable capture per local model. Never change the Qwen class globally."""

    def __init__(self, capacity, log):
        self.capacity = capacity
        self.log = log
        self.graph = None
        self.disabled = False

    def _capture(self, predictor, inputs, top_k, temperature):
        import torch

        # Only the predictor is padded. Each row has its own attention/cache.
        self.inputs = inputs.new_zeros((self.capacity, *inputs.shape[1:]))
        stream = torch.cuda.Stream(device=inputs.device)
        current = torch.cuda.current_stream(inputs.device)
        stream.wait_stream(current)
        with torch.cuda.stream(stream):
            for _ in range(2):
                _decode(predictor, self.inputs, top_k, temperature)
        current.wait_stream(stream)
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph, stream=stream):
            self.tokens = _decode(predictor, self.inputs, top_k, temperature)
        self.graph = graph
        self.log("本地配音：已启用 CUDA Graph 加速")

    @contextmanager
    def accelerate(self, model):
        """Limit the fast path to the specific predictor call made by Qwen's talker."""
        talker = getattr(getattr(model, "model", None), "talker", None)
        predictor = getattr(talker, "code_predictor", None)
        if (self.disabled or predictor is None or "generate" in vars(predictor)
                or getattr(getattr(predictor, "config", None), "_attn_implementation", None) != "sdpa"
                or len(getattr(predictor, "lm_head", ())) != _OPTIONS["max_new_tokens"]):
            yield
            return
        original = predictor.generate

        def generate(*args, inputs_embeds=None, **kwargs):
            inputs = inputs_embeds
            if (self.disabled or args or inputs is None or not inputs.is_cuda
                    or inputs.shape[1:] != (2, 1024) or len(inputs) > self.capacity
                    or kwargs != _OPTIONS):
                if inputs is not None:
                    kwargs["inputs_embeds"] = inputs
                return original(*args, **kwargs)
            try:
                if self.graph is None:
                    self._capture(predictor, inputs, kwargs["top_k"], kwargs["temperature"])
                self.inputs[:len(inputs)].copy_(inputs)
                self.graph.replay()
                # Subsequent replays overwrite the output buffer.
                return SimpleNamespace(sequences=self.tokens[:len(inputs)].clone())
            except (RuntimeError, TypeError, AttributeError, ValueError) as exc:
                self.disabled = True
                self.graph = self.inputs = self.tokens = None
                self.log(f"本地配音：CUDA Graph 不可用，改用常规推理：{exc}")
            return original(inputs_embeds=inputs, **kwargs)

        predictor.generate = generate
        try:
            yield
        finally:
            del predictor.generate
