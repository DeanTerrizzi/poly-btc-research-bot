import httpx
from test_auth import new_keys

from polybtc.account import AccountClient, AccountError


def client_with(handler):
    keys, public = new_keys()
    return AccountClient(keys, http=httpx.Client(base_url="https://example.test",
                                                 transport=httpx.MockTransport(handler))), public


def test_balances_are_read_with_signed_headers():
    import base64

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"balances": [{"currentBalance": 125.5,
                                                       "buyingPower": 100.0}]})

    client, public = client_with(handler)
    assert client.balances()[0]["buyingPower"] == 100.0
    h = seen[0].headers
    public.verify(base64.b64decode(h["X-PM-Signature"]),
                  f"{h['X-PM-Timestamp']}GET/v1/account/balances".encode())
    assert seen[0].method == "GET"


def test_refused_keys_say_so():
    client, _ = client_with(lambda request: httpx.Response(401, text="unauthorized"))
    try:
        client.balances()
    except AccountError as e:
        assert "refused the keys" in str(e)
    else:
        raise AssertionError("expected AccountError")
