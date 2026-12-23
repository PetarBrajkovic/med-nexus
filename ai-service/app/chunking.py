from .embeddings import get_models

CHUNK_SIZE = 400
CHUNK_OVERLAP = 50


def chunk_text(text: str) -> list[str]:
    encoding = get_models().tokenizer.encode(text, add_special_tokens=False)
    offsets = encoding.offsets
    words = encoding.word_ids
    if not offsets:
        return []

    def word_start(index: int) -> int:
        while index > 0 and words[index] == words[index - 1]:
            index -= 1
        return index

    chunks = []
    start = 0
    left = 0
    while start + CHUNK_SIZE < len(offsets):
        end = word_start(start + CHUNK_SIZE)
        chunks.append(text[left : offsets[end - 1][1]])
        start = word_start(end - CHUNK_OVERLAP)
        left = offsets[start][0]
    chunks.append(text[left:])
    return chunks
