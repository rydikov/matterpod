# Model and reference attribution

Weights are downloaded separately, not distributed in the source tree or Docker image. SHA-256 and immutable references are recorded in `models.lock.json` and `fixtures.lock.json`.

| Component | Source | License / usage note |
| --- | --- | --- |
| GigaAM v4 E2E RNN-T INT8 encoder / FP32 decoder | [ai-sage/GigaEdge-Models](https://huggingface.co/ai-sage/GigaEdge-Models), revision `d73a095e41605a0c943b3058d37b63e62c77fb5f`, `asr.oss.1.0.0` | MIT; included in `licenses/gigaam-MIT.txt` and downloaded with weights |
| Silero VAD 6.3 ONNX | [snakers4/silero-vad](https://github.com/snakers4/silero-vad/tree/v6.3) | MIT; `licenses/silero-MIT.txt` |
| openWakeWord 0.6.0 code | [dscripka/openWakeWord](https://github.com/dscripka/openWakeWord/tree/v0.6.0) | Apache-2.0 |
| openWakeWord pretrained models, including `hey_jarvis`, feature models and the optional `hey_mycroft` test model | [upstream license statement](https://github.com/dscripka/openWakeWord#license), release assets v0.5.1 used by 0.6.0 | Upstream labels included pretrained models CC BY-NC-SA 4.0. This prototype does not claim commercial deployment rights for those weights. Supply an appropriately licensed custom model when needed; its feature-model dependencies also require consideration. |
| GigaAM frontend conventions | [GigaEdge asr_features](https://github.com/salute-developers/giga-edge-sdk/tree/main/giga_edge/modules/features/contrib/asr_features) and the pinned ASR config | HTK triangular filters, periodic Hann, non-centered FFT, natural log. Python/NumPy implementation follows these formulas; BSD notice retained in `licenses/features-BSD.txt`. No C++ SDK runtime is bundled. |
| Russian evaluation WAV | [official GigaAM example download helper](https://github.com/salute-developers/GigaAM/blob/e9bbf2e773eedd217c6f0d3b89b9728c41332b7d/gigaam/utils.py) | Publicly provided evaluation example; a separate license for the audio recording is not stated. Download is explicit and optional; audio is not redistributed here. Reference text is the public-domain Pushkin passage and the accompanying upstream example. |
| Positive English wake-word WAV | [openWakeWord test fixture](https://github.com/dscripka/openWakeWord/blob/c8ef6912c5feccf1037b852d9bc6c7ed644135ba/tests/data/hey_mycroft_test.wav) | Upstream Apache-2.0 repository fixture; downloaded only on explicit test preparation. It tests Mycroft, not Jarvis. |

Python dependency licenses remain those of the installed packages. The service uses CPU ONNX Runtime and explicitly disables ONNX Runtime telemetry. The runtime Docker network blocks outbound internet; downloads are confined to the preparation command.
