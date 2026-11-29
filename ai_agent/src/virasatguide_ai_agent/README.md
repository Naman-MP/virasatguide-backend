# Research and generation

1. [models.py](models.py) validates monument context and reference links. [state.py](state.py) declares the narration workflow inputs.
2. [graph.py](graph.py) composes LangChain runnables for research and narration. [tools.py](tools.py) searches DuckDuckGo, then Bing. The catalogue supports narration when suitable search results are unavailable.
3. [providers.py](providers.py) uses LangChain ChatOpenAI against Vultr Inference, with one chat model for prose and schema-bound tour and travel responses. It validates response data and maps provider errors to safe application messages.
4. The backend caches narration, validates travel context, and renders audio and PDFs separately.
