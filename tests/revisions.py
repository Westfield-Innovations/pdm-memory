"""Store a chain of revisions the way a producer that keeps them does."""

from pdm_memory.core.signature import SignatureRecord


def link_revisions(mem, *ids, texts):
    """Rows ``ids``, oldest first: all but the last are deleted and linked both ways."""
    storage = mem._storage
    for index, (memory_id, text) in enumerate(zip(ids, texts)):
        metadata = {}
        if index:
            metadata["supersedes"] = ids[index - 1]
            metadata["revision"] = index + 1
        if index < len(ids) - 1:
            metadata["superseded_by"] = ids[index + 1]
        storage.save(SignatureRecord(
            id=memory_id, user=mem._user, compressed_fact=text,
            intent_tags=["jar", "colour", "kitchen"], metadata=metadata,
        ))
    for memory_id in ids[:-1]:
        storage.delete(memory_id, user=mem._user)
