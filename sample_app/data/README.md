# SQuAD v1.1 subset

## Contents

- `squad_subset/questions.jsonl`: 60 questions with all reference answers (`id`, `question`,
  `answers`, `context_id`, `title`).
- `squad_subset/corpus.jsonl`: 229 paragraphs (`id`, `title`, `text`). That's every paragraph of
  the 5 articles the questions come from: Doctor Who; Fresno, California; Pharmacy;
  United Methodist Church; Victoria and Albert Museum.

`build_subset.py` regenerates both files deterministically (fixed seed) from the official
`dev-v1.1.json`, and checks the file's SHA-256 first:

```sh
python -I sample_app/data/build_subset.py path/to/dev-v1.1.json
```

## Attribution and license

The questions, answers and paragraphs come from the **Stanford Question Answering Dataset
(SQuAD) v1.1**, development set:

> Pranav Rajpurkar, Jian Zhang, Konstantin Lopyrev and Percy Liang. 2016.
> *SQuAD: 100,000+ Questions for Machine Comprehension of Text.* EMNLP 2016.
> https://rajpurkar.github.io/SQuAD-explorer/

SQuAD is distributed under the **Creative Commons Attribution-ShareAlike 4.0 International
(CC BY-SA 4.0)** license: https://creativecommons.org/licenses/by-sa/4.0/. The paragraphs are
from English Wikipedia articles, also licensed CC BY-SA.

**Changes made:** a deterministic subset was selected (5 articles, 60 questions, one per
paragraph), duplicate reference answers were removed, whitespace was trimmed, and the data was
converted from SQuAD JSON to JSON Lines. No text was edited.

Under ShareAlike terms, this subset (the files in `squad_subset/`) is redistributed under
CC BY-SA 4.0. That license covers the data only, not the rest of this repository's code.
