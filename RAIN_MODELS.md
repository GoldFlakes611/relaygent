# UCSD RAIN model catalog

UCSD RAIN is an OpenAI-compatible model service at
`https://tritonai-api.ucsd.edu/v1`. Authentication uses `TRITONAI_API_KEY`
(Relaygent obtains it through `rain-opencode`'s Keychain lookup).

This catalog was retrieved from the live `GET /v1/models` endpoint on
**2026-12-06**. The endpoint reports `max_input_tokens` and
`max_output_tokens`; the context window below is `max_input_tokens`.

## Chat models

| Model ID | Context window | Max output | Notes |
| --- | ---: | ---: | --- |
| `api-deepseek-4.1-flash` | 524,288 (512K) | 524,288 | Configured in Relaygent; default model |
| `api-glm-5.3-flash` | 500,000 | 500,000 | Configured in Relaygent |
| `api-muse-glimmer-30b` | 262,144 (256K) | 262,144 | Configured in Relaygent |
| `api-default` | 500,000 | 500,000 | RAIN alias/default route |
| `api-heavy` | 524,288 (512K) | 524,288 | RAIN "heavy" route |

## Other modalities

| Model ID | Mode | Context window | Max output | Notes |
| --- | --- | ---: | ---: | --- |
| `api-open-jev` | decisions | 256,000 | 256,000 | Decision/classification endpoint |
| `api-cohere-transcribe` | audio_transcription | 1,024 | 1,024 | Speech-to-text |
| `api-lightonocr-1b` | — | 8,192 | 4,096 | OCR |
| `api-tgpt-embeddings` | embedding | 4,096 | 4,096 | Embeddings |

## Unannotated

| Model ID | Notes |
| --- | --- |
| `nrp/gemma-4-31b` | Returned by `/v1/models` without mode or token limits |

## Relaygent configuration

Only the three chat models listed below are in Relaygent's allowlist by
default (see `~/.relaygent/config.json`); you can add any other chat model ID
above using the same launcher:

```json
"models": {
  "rain/api-glm-5.3-flash": ["~/.local/bin/rain-opencode"],
  "rain/api-deepseek-4.1-flash": ["~/.local/bin/rain-opencode"],
  "rain/api-muse-glimmer-30b": ["~/.local/bin/rain-opencode"]
}
```

To refresh this list:

```sh
curl -sS -H "Authorization: Bearer $TRITONAI_API_KEY" \
  https://tritonai-api.ucsd.edu/v1/models | python3 -m json.tool
```
