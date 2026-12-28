# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""pdm_memory.ingest package."""
from pdm_memory.ingest.auto_signature import AutoSignatureGenerator, SignatureModelError
from pdm_memory.ingest.batch import BatchProcessor
from pdm_memory.ingest.ingester import DataIngester

__all__ = ["AutoSignatureGenerator", "BatchProcessor", "DataIngester", "SignatureModelError"]
