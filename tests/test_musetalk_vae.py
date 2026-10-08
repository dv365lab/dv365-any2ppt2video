"""VAE postprocessing must transfer bytes without changing the upstream pixels."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from drivers import musetalk_fast

try:
    import numpy as np
    import torch
except ImportError:
    torch = None


class VAEPatchScopeTests(unittest.TestCase):
    def test_cpu_or_fake_tensor_uses_original_and_restores_method(self):
        calls = []

        class FakeVAE:
            def decode_latents(self, latents):
                calls.append(latents)
                return "original pixels"

        original = FakeVAE.decode_latents
        instance = FakeVAE()
        with musetalk_fast.cuda_vae_postprocessing(vae_class=FakeVAE):
            self.assertIsNot(FakeVAE.decode_latents, original)
            self.assertEqual(instance.decode_latents(object()), "original pixels")
            self.assertEqual(instance.decode_latents(SimpleNamespace(is_cuda=False)), "original pixels")
        self.assertEqual(len(calls), 2)
        self.assertIs(FakeVAE.decode_latents, original)

    def test_scope_restores_after_failure_and_can_be_reentered(self):
        class FakeVAE:
            def decode_latents(self, latents):
                raise RuntimeError("decode failed")

        original = FakeVAE.decode_latents
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "decode failed"):
                with musetalk_fast.cuda_vae_postprocessing(vae_class=FakeVAE):
                    FakeVAE().decode_latents(object())
            self.assertIs(FakeVAE.decode_latents, original)

    def test_disabled_scope_requires_neither_musetalk_nor_torch(self):
        with musetalk_fast.cuda_vae_postprocessing(enabled=False):
            pass


@unittest.skipIf(torch is None, "PyTorch is available in the GPU environment")
class VAEQuantizationTests(unittest.TestCase):
    @staticmethod
    def upstream_pixels(image):
        array = image.detach().cpu().permute(0, 2, 3, 1).float().numpy()
        return (array * 255).round().astype("uint8")[..., ::-1]

    def assert_quantization_equal(self, normalized):
        devices = ["cpu"] + (["cuda"] if torch.cuda.is_available() else [])
        for device in devices:
            with self.subTest(device=device, dtype=str(normalized.dtype)):
                tensor = normalized.to(device)
                actual = musetalk_fast.quantize_vae_image(tensor)
                np.testing.assert_array_equal(actual, self.upstream_pixels(tensor))
                self.assertEqual(actual.dtype, np.uint8)
                self.assertTrue(actual.flags.c_contiguous)

    def test_every_finite_fp16_value_after_upstream_normalization(self):
        # Exhaustive bit patterns also include subnormals, signed zero and saturation.
        values = np.arange(2**16, dtype=np.uint16).view(np.float16)
        values = values[np.isfinite(values)]
        values = np.pad(values, (0, (-len(values)) % 3))
        image = torch.from_numpy(values.copy()).reshape(1, 3, 1, -1)
        self.assert_quantization_equal((image / 2 + 0.5).clamp(0, 1))

    def test_fp32_rounding_boundaries_and_rgb_order(self):
        boundaries = (np.arange(255, dtype=np.float32) + np.float32(0.5)) / np.float32(255)
        values = np.concatenate((np.nextafter(boundaries, np.float32(0)), boundaries,
                                 np.nextafter(boundaries, np.float32(1))))
        image = torch.from_numpy(values).reshape(1, 3, 1, -1)
        self.assert_quantization_equal(image)
        rgb = torch.tensor([[[[1.0]], [[0.5]], [[0.0]]]])
        np.testing.assert_array_equal(musetalk_fast.quantize_vae_image(rgb), [[[[0, 128, 255]]]])

    def test_random_fp16_batches_match_upstream(self):
        generator = torch.Generator().manual_seed(7301)
        image = torch.randn((3, 3, 64, 64), generator=generator).half()
        self.assert_quantization_equal((image / 2 + 0.5).clamp(0, 1))

    def test_only_contiguous_uint8_pixels_cross_to_cpu(self):
        original_cpu = torch.Tensor.cpu
        transfers = []

        def observed_cpu(tensor, *args, **kwargs):
            transfers.append((tensor.dtype, tensor.is_contiguous(), tensor.device.type))
            return original_cpu(tensor, *args, **kwargs)

        device = "cuda" if torch.cuda.is_available() else "cpu"
        image = torch.full((2, 3, 8, 8), 0.5, dtype=torch.float16, device=device)
        with patch.object(torch.Tensor, "cpu", observed_cpu):
            musetalk_fast.quantize_vae_image(image)
        self.assertEqual(transfers, [(torch.uint8, True, device)])

    @unittest.skipUnless(torch is not None and torch.cuda.is_available(), "CUDA tensor check")
    def test_cuda_decode_patches_existing_instance_only_within_scope(self):
        class StubDecoder:
            dtype = torch.float16

            def decode(self, latents):
                self.seen = latents
                return SimpleNamespace(sample=latents)

        class StubVAE:
            scaling_factor = 0.18215

            def __init__(self):
                self.vae = StubDecoder()

            def decode_latents(self, latents):
                latents = (1 / self.scaling_factor) * latents
                image = self.vae.decode(latents.to(self.vae.dtype)).sample
                return VAEQuantizationTests.upstream_pixels((image / 2 + 0.5).clamp(0, 1))

        instance = StubVAE()
        original = StubVAE.decode_latents
        latents = torch.linspace(-0.5, 0.5, 3 * 16 * 16, device="cuda", dtype=torch.float16).reshape(1, 3, 16, 16)
        expected = instance.decode_latents(latents)
        with musetalk_fast.cuda_vae_postprocessing(vae_class=StubVAE):
            for _ in range(2):
                np.testing.assert_array_equal(instance.decode_latents(latents), expected)
        self.assertIs(StubVAE.decode_latents, original)


if __name__ == "__main__":
    unittest.main()
