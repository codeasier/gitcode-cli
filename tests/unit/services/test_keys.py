from unittest.mock import MagicMock

import pytest

from gitcode_cli.services.keys import SSHKeyService


@pytest.mark.parametrize("key_id", [True, 0, -1, "../user", "1?query"])
def test_delete_rejects_invalid_id(key_id):
    client = MagicMock()
    with pytest.raises(ValueError):
        SSHKeyService(client).delete(key_id)
    client.delete.assert_not_called()


def test_public_key_calls_return_raw_data():
    client = MagicMock()
    keys = SSHKeyService(client)
    assert keys.list_page(2, 50) is client.get.return_value
    client.get.assert_called_once_with("/user/keys", params={"page": 2, "per_page": 50})
    assert keys.add("office", "synthetic") is client.post.return_value
    client.post.assert_called_once_with("/user/keys", json={"title": "office", "key": "synthetic"})
    assert keys.delete(42) is client.delete.return_value
    client.delete.assert_called_once_with("/user/keys/42")
