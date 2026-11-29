# Virasat narration agent

The [LangChain workflow](src/virasatguide_ai_agent/README.md) researches a validated monument and generates grounded narration using Vultr. The same chat client handles structured tour answers and trip plans.

Set `VULTR_INFERENCE_API_KEY` in the backend environment and run `uv sync` from the repository root. Vultr speech uses that same key via the backend audio route.
