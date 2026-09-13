# services/groq_client.py
import json
from groq import Groq
from config import GROQ_API_KEY

client = Groq(api_key=GROQ_API_KEY)




def enrich_movie(title, overview, genres, release_date, is_adult_flagged):
    prompt = f"""You are tagging a movie for a browsable recommendation system, similar to Netflix-style category tags.

Movie title: {title}
Release date: {release_date}
TMDB genres: {", ".join(genres)}
TMDB flagged as adult content: {is_adult_flagged}
TMDB overview: {overview}

Generate tags a real user would actually browse or search by — think "genre + vibe" categories like the ones streaming platforms use (e.g. "heist", "coming-of-age", "buddy-comedy", "revenge", "underdog", "workplace-drama", "supernatural", "spy-thriller", "road-trip").

STRICT RULES for keywords:
- Only include tags a viewer would use to FIND a movie they want to watch, never tags describing a character's personal struggles, diagnoses, or sensitive real-life topics (e.g. never use "illness", "grief", "trauma", "disability", "addiction" as standalone browsing tags — if that's part of the story, focus instead on the WATCHING EXPERIENCE genre/tone, like "emotional-drama" or "tearjerker" instead).
- Prefer widely-recognized genre/subgenre/vibe combinations over literary or clinical descriptions.
- Keywords must be short (1-3 words), lowercase, hyphenated if multi-word.

Respond with ONLY a JSON object (no other text, no markdown formatting) with these exact fields:

{{
  "summary": "A 2-3 sentence engaging story summary, written fresh (not copied from the overview above)",
  "keywords": ["3 to 6 browsable genre/vibe tags following the strict rules above"],
  "audience_type": "one of: action-family, action-adult, action-kids, comedy-family, comedy-adult, comedy-kids, drama-family, drama-adult, thriller-adult, horror-adult, animation-family, animation-kids, romance-adult, romance-family, or a similarly formatted combination that best fits this specific movie"
}}"""

    response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        max_tokens=800,
        messages=[{"role": "user", "content": prompt}],
    )

    raw_text = response.choices[0].message.content.strip()

    if raw_text.startswith("```"):
        raw_text = raw_text.strip("`")
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
        raw_text = raw_text.strip()

    return json.loads(raw_text)