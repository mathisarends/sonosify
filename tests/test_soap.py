import httpx2
import pytest

from sonosify import LocalAPIError, NetworkError, UPnPError
from sonosify.soap import soap_call


def _client(
    handler: httpx2.MockTransport | None = None, **kwargs: object
) -> httpx2.AsyncClient:
    transport = handler or httpx2.MockTransport(lambda request: httpx2.Response(200))
    return httpx2.AsyncClient(transport=transport, **kwargs)


async def test_soap_call_sorts_and_escapes_envelope_args() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            text=(
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                "<s:Body></s:Body></s:Envelope>"
            ),
        )

    async with _client(httpx2.MockTransport(handler)) as client:
        await soap_call(
            client,
            "http://host/Control",
            "urn:test",
            action="DoThing",
            args={"B": "x&y", "A": "1"},
        )

    envelope = requests[0].content.decode()
    assert envelope.index("<A>1</A>") < envelope.index("<B>x&amp;y</B>")
    assert requests[0].headers["SOAPACTION"] == '"urn:test#DoThing"'


async def test_soap_call_parses_successful_response() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["SOAPACTION"] == '"urn:test#GetVolume"'
        return httpx2.Response(
            200,
            text=(
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                '<s:Body><u:GetVolumeResponse xmlns:u="urn:test">'
                "<CurrentVolume>23</CurrentVolume>"
                "</u:GetVolumeResponse></s:Body></s:Envelope>"
            ),
        )

    async with _client(httpx2.MockTransport(handler)) as client:
        result = await soap_call(
            client, "http://host/Control", "urn:test", action="GetVolume"
        )
    assert result == {"CurrentVolume": "23"}


async def test_soap_call_raises_upnp_error_on_server_fault() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500,
            text=(
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                "<s:Body><s:Fault><detail>"
                '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0">'
                "<errorCode>701</errorCode>"
                "<errorDescription>Transition not available</errorDescription>"
                "</UPnPError></detail></s:Fault></s:Body></s:Envelope>"
            ),
        )

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(UPnPError) as excinfo:
        await run()
    assert excinfo.value.code == "701"
    assert "Transition not available" in str(excinfo.value)
    with pytest.raises(AttributeError):
        excinfo.value.code = "0"


async def test_soap_call_raises_network_error_when_fault_has_no_upnp_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500,
            text=(
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                "<s:Body><s:Fault><detail>unexpected</detail></s:Fault></s:Body>"
                "</s:Envelope>"
            ),
        )

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(NetworkError, match="500"):
        await run()


async def test_soap_call_raises_network_error_for_unparseable_server_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="internal error")

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(NetworkError, match="500"):
        await run()


async def test_soap_call_translates_network_timeout() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("timed out", request=request)

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(NetworkError, match="timed out"):
        await run()


async def test_soap_call_translates_other_request_errors() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(NetworkError, match="failed"):
        await run()


async def test_soap_call_returns_empty_dict_for_non_ok_success_status() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(204)

    async with _client(httpx2.MockTransport(handler)) as client:
        result = await soap_call(
            client, "http://host/Control", "urn:test", action="Play"
        )
    assert result == {}


async def test_soap_call_raises_network_error_when_upnp_error_has_no_details() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            500,
            text=(
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                "<s:Body><s:Fault><detail>"
                '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"/>'
                "</detail></s:Fault></s:Body></s:Envelope>"
            ),
        )

    async def run() -> None:
        async with _client(httpx2.MockTransport(handler)) as client:
            await soap_call(client, "http://host/Control", "urn:test", action="Play")

    with pytest.raises(NetworkError, match="500"):
        await run()


async def test_soap_call_rejects_an_unparseable_response() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="not xml")

    async with _client(httpx2.MockTransport(handler)) as client:
        with pytest.raises(LocalAPIError, match="invalid SOAP response"):
            await soap_call(client, "http://host/Control", "urn:test", action="Play")
