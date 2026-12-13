# Kiro Models Reference

Catalog of available Kiro IDE models, credit multipliers, and recommended roles.

## Model Catalog

| Model | Credit Multiplier | Context / Notes | Best Used For |
| :--- | :---: | :--- | :--- |
| **Auto** | `1x Credit` | Models chosen by task for optimal usage and consistent quality | General default when unsure |
| **Amazon Ergo** | `1.2x Credit` | Experimental preview of Amazon Ergo 1.0 with 1M context window | Large-context tasks |
| **Claude Opus 5.5** | `2x Credit` | 1M context window | Hardest architecture / debugging |
| **Claude Sonnet 5.5** | `1.3x Credit` | 1M context window | High-accuracy multi-file coding |
| **Claude Haiku 5.5** | `0.06x Credit` | Fast, ultra-cheap | Routine edits, running commands, test/eval runs |
| **GPT 5.6 Sol** | `4.4x Credit` | OpenAI GPT 5.6 Sol with 1M context window | Heavyweight reasoning (expensive) |
| **GPT 5.6 Terra** | `2.2x Credit` | OpenAI GPT 5.6 Terra with 1M context window | Complex coding/analysis |
| **GPT 5.6 Luna** | `0.6x Credit` | OpenAI GPT 5.6 Luna with 1M context window | Balanced speed & cost |
| **Grok 4.7** | `2.7x Credit` | Experimental preview of xAI Grok 4.7 | Complex reasoning |
| **Claude Opus 5** | `2.2x Credit` | 1M context window | Complex debugging |
| **Claude Sonnet 5** | `1.3x Credit` | 1M context window | Multi-file implementation |
| **Claude Opus 4.8** | `2.2x Credit` | 1M context window | Complex debugging |
| **Claude Opus 4.7** | `2.2x Credit` | 1M context window | Complex debugging |
| **Claude Opus 4.6** | `2.2x Credit` | 1M context window | Complex debugging |
| **Claude Sonnet 4.6** | `1.3x Credit` | 1M context window | Multi-file implementation |
| **Claude Opus 4.5** | `2.2x Credit` | Standard context | Legacy complex tasks |
| **Claude Sonnet 4.5** | `1.3x Credit` | Standard context | Legacy coding tasks |
| **Claude Haiku 4.5** | `0.4x Credit` | Latest Claude Haiku 4.5 | Fast tasks (prefer Haiku 5.5 at 0.06x) |
| **Deepseek v3.2** | `0.25x Credit` | Experimental preview of DeepSeek V3.2 | Cheap coding/reasoning |
| **MiniMax M2.5** | `0.25x Credit` | MiniMax M2.5 model | Cheap general coding |
| **MiniMax M2.1** | `0.15x Credit` | Experimental preview of MiniMax M2.1 | Ultra-cheap coding |
| **GLM 5** | `0.5x Credit` | GLM-5 model | Balanced coding |
| **Qwen3 Coder Next** | `0.05x Credit` | Experimental preview of Qwen3 Coder Next | Cheapest code-only edits |

## Quick Picks
- **Routine / scripted tasks (like updating `_judge_one` + running `run_evals.py`):** **Claude Haiku 5.5 (`0.06x Credit`)** or **Qwen3 Coder Next (`0.05x Credit`)**.
- **Balanced multi-file implementation:** **GPT 5.6 Luna (`0.6x Credit`)** or **Claude Sonnet 5.5 (`1.3x Credit`)**.
- **Hard debugging / architecture:** **Claude Opus 5.5 (`2x Credit`)**.
