from pdm_memory.storage.portable_errors import DriveUnsafeError, StoreError


def test_every_error_has_its_own_code_and_message():
    kinds = StoreError.__subclasses__()
    assert len(kinds) == 14
    assert len({kind.code for kind in kinds}) == 14
    for kind in kinds:
        assert str(kind()) == kind.message


def test_a_detail_replaces_the_message():
    assert (
        str(DriveUnsafeError("This is a network drive.")) == "This is a network drive."
    )
