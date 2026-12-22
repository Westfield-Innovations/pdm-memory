"""The smallest valid record of each type, as ``(type, collection, data)``."""

NOW = "2026-12-21T10:00:00+00:00"


def memory(memory_id, collection="c", **changes):
    data = {
        "id": memory_id,
        "status": "current",
        "compressed_fact": f"fact {memory_id}",
        "created_at": NOW,
        "p_magnitude": 50.0,
        "drawer_domain": "general",
        **changes,
    }
    return "memory", collection, data


def old(memory_id, next_id, collection="c", **changes):
    return memory(memory_id, collection, status="superseded", superseded_by=next_id, **changes)


def drawer(domain, collection="c", **changes):
    return "drawer", collection, {"domain": domain, **changes}


def source_event(event_id, collection="c", **changes):
    data = {
        "id": event_id,
        "event_type": "chat_message",
        "occurred_at": NOW,
        "observed_at": NOW,
        "ingested_at": NOW,
        "content_hash": f"hash-{event_id}",
        **changes,
    }
    return "source_event", collection, data


def entity(entity_id, collection="c", **changes):
    data = {"id": entity_id, "canonical_name": f"name {entity_id}", "created_at": NOW, **changes}
    return "entity", collection, data


def mention(mention_id, collection="c", **changes):
    data = {"id": mention_id, "surface_form": "Alex", "observed_at": NOW, **changes}
    return "mention", collection, data


def link(pressure_id, neighbor_id, collection="c", **changes):
    data = {
        "pressure_id": pressure_id,
        "neighbor_id": neighbor_id,
        "kind": "support",
        "status_at_write": "VALIDATED",
        "v_at_write": 0.5,
        "written_at": NOW,
        **changes,
    }
    return "link", collection, data


def field_membership(row_id, entity_id, collection="c", **changes):
    data = {
        "id": row_id,
        "entity_id": entity_id,
        "field_id": "work",
        "valid_from": NOW,
        "created_at": NOW,
        **changes,
    }
    return "field_membership", collection, data


def memory_field(row_id, signature_id, collection="c", **changes):
    data = {
        "id": row_id,
        "signature_id": signature_id,
        "field_id": "work",
        "valid_from": NOW,
        "created_at": NOW,
        **changes,
    }
    return "memory_field", collection, data


def relationship(row_id, source, target, collection="c", **changes):
    data = {
        "id": row_id,
        "source_entity_id": source,
        "target_entity_id": target,
        "relationship_type": "colleague",
        "valid_from": NOW,
        "created_at": NOW,
        **changes,
    }
    return "relationship", collection, data


def coverage_gap(source, collection="c", **changes):
    data = {"source": source, "gap_from": NOW, "gap_to": NOW, **changes}
    return "coverage_gap", collection, data
