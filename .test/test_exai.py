import os
from exa_py import Exa

exa = Exa(api_key=os.getenv("EXA_API_KEY", "your-api-key-here"))
query = "Explain modern applications of the Quantum Hall Effect"
results = exa.search(
    query,
    num_results=3,
    type="auto",  # Semantic/neural search mode
    contents={"highlights": True}  # Returns clean, relevant snippets
)

print(f"--- Search Results for: '{query}' ---")
for result in results.results:
    print(f"\nTitle: {result.title}")
    print(f"URL: {result.url}")
    if hasattr(result, "highlights") and result.highlights:
        print(f"Highlight: {result.highlights[0]}")


response = exa.answer("What are the primary applications of Quantum Hall Effect?")
print("\n--- Direct Answer ---")
print(response.answer)