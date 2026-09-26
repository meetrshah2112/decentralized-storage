CHUNK_SIZE = 4 * 1024 * 1024


def split_data(data):
    """
    Split binary data into fixed-size chunks.
    """

    chunks = []

    for start in range(0, len(data), CHUNK_SIZE):
        chunk = data[start:start + CHUNK_SIZE]
        chunks.append(chunk)

    return chunks


def combine_chunks(chunks):
    """
    Reconstruct the original binary data
    from chunks in their original order.
    """

    return b"".join(chunks)