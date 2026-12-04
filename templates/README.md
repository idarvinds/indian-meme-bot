# Picture-template library

Each candidate offers Gemini a weighted random shortlist of 8 templates. At least 5 come from the latest Indian templates on indianmemetemplates.com (fetched live through its public WordPress API; posts from the last 120 days, newest and Trending weighted highest). The rest come from the curated desi templates in catalog.json and Imgflip's free popularity feed. Portrait templates are fitted into the 4:5 frame with white side margins instead of being skipped. Templates used in the last 12 candidates (`state/history.json`) and anything rejected today are skipped. Popularity is NOT proof of current Indian virality. No Imgflip account or paid image-generation API is used.

## Custom Indian templates

Add entries to catalog.json, either with an `image_url` on i.imgflip.com or a local file uploaded under templates/ (`path`):

```json
[{
  "id": "my-reaction",
  "name": "My permitted two-panel reaction",
  "path": "templates/my-reaction.jpg",
  "panels": 2,
  "usage": "When to use this format (helps Gemini pick it for the right joke)",
  "boxes": [[0.52, 0.04, 0.46, 0.42], [0.52, 0.54, 0.46, 0.42]],
  "source": "Record permission or license here"
}]
```

Boxes are normalized x/y/width/height within the image. They must match its actual blank regions. If boxes are omitted, captions go in white bands above and below the image, preserving the picture. Local entries override matching external IDs.

## Limitations and safety

- No claim that all popular templates are new or India-specific.
- Public image availability is not a reuse license. Review template rights before publication, and prefer your own or permitted assets.
- Source URL must match a supplied headline published within 24 hours. This validates provenance, not the truth of every joke.
- Digit-containing image text and captions are blocked to avoid unsupported numerical price/score claims.
- No Google Drive sync is installed. Connected chat authorization does not automatically grant GitHub Actions Drive access.
- The bundled desi templates are Imgflip user uploads of film stills, and the latest templates are film/TV/viral stills collected by indianmemetemplates.com. Neither source grants reuse rights; review what you publish.
- Words that block a latest template (politics, religion, slurs, audio/video posts) are in BLOCKED_TEMPLATE_WORDS in src/visual_memes.py.
