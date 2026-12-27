from __future__ import annotations

import json
import os
import subprocess
import sys
from io import StringIO
from json import JSONDecodeError
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from zyte_api import RequestError
from zyte_api.__main__ import _get_argument_parser, read_input, run

if TYPE_CHECKING:
    from collections.abc import Iterable

    from tests.mockserver import MockServer


class MockRequestError(RequestError):
    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            query={},
            response_content=json.dumps(forbidden_domain_response()).encode(),
            request_info=None,
            history=None,
            **kwargs,
        )


def get_json_content(file_object):
    if not file_object:
        return None

    file_path = file_object.name
    try:
        with Path(file_path).open() as file:
            return json.load(file)
    except JSONDecodeError:
        pass


def forbidden_domain_response() -> dict[str, Any]:
    return {
        "type": "/download/temporary-error",
        "title": "Temporary Downloading Error",
        "status": 520,
        "detail": "There is a downloading problem which might be temporary. Retry in N seconds from 'Retry-After' header or open a support ticket from https://support.zyte.com/support/tickets/new if it fails consistently.",
    }


async def fake_exception(value=True):
    # Simulating an error condition
    if value:
        raise MockRequestError

    create_session_mock = AsyncMock()
    return await create_session_mock.coroutine()


@pytest.mark.parametrize(
    ("queries", "expected_response", "store_errors", "exception"),
    (
        (
            # test if it stores the error(s) also by adding flag
            (
                [
                    {
                        "url": "https://forbidden.example",
                        "browserHtml": True,
                        "echoData": "https://forbidden.example",
                    }
                ],
                forbidden_domain_response(),
                True,
                fake_exception,
            ),
            # test with store_errors=False
            (
                [
                    {
                        "url": "https://forbidden.example",
                        "browserHtml": True,
                        "echoData": "https://forbidden.example",
                    }
                ],
                None,  # expected response should be None
                False,
                fake_exception,
            ),
        )
    ),
)
@pytest.mark.asyncio
async def test_run(queries, expected_response, store_errors, exception):
    tmp_path = Path("temporary_file.jsonl")
    temporary_file = tmp_path.open("w")  # noqa: ASYNC230
    n_conn = 5
    api_url = "https://example.com"
    api_key = "fake_key"
    retry_errors = True
    trust_env = True

    # Create a mock for AsyncZyteAPI
    async_client_mock = Mock()

    # Create a mock for the iter method
    request_parallel_mock = Mock()
    async_client_mock.return_value.iter = request_parallel_mock

    # Patch the AsyncZyteAPI class in __main__ with the mock
    with (
        patch("zyte_api.__main__.AsyncZyteAPI", async_client_mock),
        patch("zyte_api.__main__.create_session") as create_session_mock,
    ):
        # Mock create_session to return an AsyncMock
        create_session_mock.return_value = AsyncMock()

        # Set up the AsyncZyteAPI instance to return the mocked iterator
        async_client_mock.return_value.iter.return_value = [
            exception(),
        ]

        # Call the run function with the mocked AsyncZyteAPI
        await run(
            queries=queries,
            out=temporary_file,
            n_conn=n_conn,
            api_url=api_url,
            api_key=api_key,
            retry_errors=retry_errors,
            store_errors=store_errors,
            trust_env=trust_env,
        )

    assert async_client_mock.call_args.kwargs["trust_env"] is True
    create_session_mock.assert_called_once_with(
        connection_pool_size=n_conn,
        trust_env=True,
    )

    assert get_json_content(temporary_file) == expected_response
    tmp_path.unlink()


@pytest.mark.asyncio
async def test_run_stop_on_errors_false(mockserver):
    queries = [{"url": "https://exception.example", "httpResponseBody": True}]
    with (
        NamedTemporaryFile("w") as output_file,
        pytest.warns(
            DeprecationWarning, match=r"^The stop_on_errors parameter is deprecated\.$"
        ),
    ):
        await run(
            queries=queries,
            out=output_file,
            n_conn=1,
            api_url=mockserver.urljoin("/"),
            api_key="a",
            stop_on_errors=False,
        )


@pytest.mark.asyncio
async def test_run_stop_on_errors_true(mockserver):
    query = {"url": "https://exception.example", "httpResponseBody": True}
    queries = [query]
    with (
        NamedTemporaryFile("w") as output_file,
        pytest.warns(
            DeprecationWarning, match=r"^The stop_on_errors parameter is deprecated\.$"
        ),
        pytest.raises(RequestError) as exc_info,
    ):
        await run(
            queries=queries,
            out=output_file,
            n_conn=1,
            api_url=mockserver.urljoin("/"),
            api_key="a",
            stop_on_errors=True,
        )
    assert exc_info.value.query == query


def _run(
    *,
    input_: str,
    mockserver: MockServer,
    cli_params: Iterable[str] | None = None,
    stdin: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    cli_params = cli_params or ()
    with NamedTemporaryFile("w") as url_list:
        url_list.write(input_)
        url_list.flush()
        # Note: Using “python -m zyte_api” instead of “zyte-api”, and pointing
        # PYTHONPATH at the source tree instead of letting the subprocess use
        # the installed copy, enables coverage tracking to work.
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "zyte_api",
                "--api-key",
                "a",
                "--api-url",
                mockserver.urljoin("/"),
                "-" if stdin else url_list.name,
                *cli_params,
            ],
            input=input_.encode() if stdin else None,
            capture_output=True,
            check=False,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)},
        )


def test_empty_input(mockserver):
    result = _run(input_="", mockserver=mockserver)
    assert result.returncode
    assert result.stdout == b""
    assert result.stderr == b"No input queries found. Is the input file empty?\n"


def test_trust_env_flag_parsing() -> None:
    parser = _get_argument_parser()
    args = parser.parse_args(["--trust-env", "--api-key", "a", "README.rst"])
    assert args.trust_env is True


def test_intype_txt_implicit(mockserver):
    result = _run(input_="https://a.example", mockserver=mockserver)
    assert not result.returncode
    assert (
        result.stdout
        == b'{"url": "https://a.example", "browserHtml": "<html><body>Hello<h1>World!</h1></body></html>"}\n'
    )


def test_intype_txt_explicit(mockserver):
    result = _run(
        input_="https://a.example",
        mockserver=mockserver,
        cli_params=["--intype", "txt"],
    )
    assert not result.returncode
    assert (
        result.stdout
        == b'{"url": "https://a.example", "browserHtml": "<html><body>Hello<h1>World!</h1></body></html>"}\n'
    )


def test_intype_jsonl_implicit(mockserver):
    result = _run(
        input_='{"url": "https://a.example", "browserHtml": true}',
        mockserver=mockserver,
    )
    assert not result.returncode
    assert (
        result.stdout
        == b'{"url": "https://a.example", "browserHtml": "<html><body>Hello<h1>World!</h1></body></html>"}\n'
    )


def test_intype_jsonl_explicit(mockserver):
    result = _run(
        input_='{"url": "https://a.example", "browserHtml": true}',
        mockserver=mockserver,
        cli_params=["--intype", "jl"],
    )
    assert not result.returncode
    assert (
        result.stdout
        == b'{"url": "https://a.example", "browserHtml": "<html><body>Hello<h1>World!</h1></body></html>"}\n'
    )


def test_stdin(mockserver):
    result = _run(
        input_="https://a.example",
        mockserver=mockserver,
        cli_params=["-p", '{"httpResponseBody": true}'],
        stdin=True,
    )
    assert not result.returncode
    assert b'"httpResponseBody"' in result.stdout


def test_params_txt(mockserver):
    result = _run(
        input_="https://a.example",
        mockserver=mockserver,
        cli_params=["-p", '{"httpResponseBody": true}'],
    )
    assert not result.returncode
    assert b"browserHtml" not in result.stdout
    assert b'"httpResponseBody"' in result.stdout


def test_params_jsonl(mockserver):
    result = _run(
        input_='{"url": "https://a.example", "browserHtml": true}',
        mockserver=mockserver,
        cli_params=["-p", '{"browserHtml": false, "httpResponseBody": true}'],
    )
    assert not result.returncode
    assert b'"browserHtml"' in result.stdout
    assert b'"httpResponseBody"' in result.stdout


@pytest.mark.parametrize("value", ("{", "[]"))
def test_params_invalid(value, capsys):
    parser = _get_argument_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--params", value, "README.rst"])
    assert "--params/-p" in capsys.readouterr().err


def test_read_input_txt():
    assert read_input(StringIO("https://a.example\n\n"), "txt") == [
        {
            "url": "https://a.example",
            "browserHtml": True,
            "echoData": "https://a.example",
        }
    ]


def test_read_input_txt_params():
    parser = _get_argument_parser()
    args = parser.parse_args(["-p", '{"httpResponseBody": true}', "README.rst"])
    assert read_input(StringIO("https://a.example\n"), "txt", args.params) == [
        {
            "url": "https://a.example",
            "httpResponseBody": True,
            "echoData": "https://a.example",
        }
    ]


def test_read_input_jl_params():
    input_fp = StringIO('{"url": "https://a.example", "browserHtml": true}\n\n')
    params = {"browserHtml": False, "httpResponseBody": True}
    assert read_input(input_fp, "jl", params) == [
        {
            "url": "https://a.example",
            "browserHtml": True,
            "httpResponseBody": True,
            "echoData": "https://a.example",
        }
    ]


def test_read_input_empty():
    assert read_input(StringIO(""), "txt") == []


@pytest.mark.flaky(reruns=16)
def test_limit_and_shuffle(mockserver):
    result = _run(
        input_="https://a.example\nhttps://b.example",
        mockserver=mockserver,
        cli_params=["--limit", "1", "--shuffle"],
    )
    assert not result.returncode
    assert (
        result.stdout
        == b'{"url": "https://b.example", "browserHtml": "<html><body>Hello<h1>World!</h1></body></html>"}\n'
    )


def test_run_non_json_response(mockserver):
    result = _run(
        input_="https://nonjson.example",
        mockserver=mockserver,
    )
    assert not result.returncode
    assert result.stdout == b""
    assert b"json.decoder.JSONDecodeError" in result.stderr


@pytest.mark.parametrize(
    ("url", "expected"),
    (
        (
            "https://exception.example",
            {
                "status": 401,
                "type": "/auth/key-not-found",
                "title": "Authentication Key Not Found",
                "detail": "The authentication key is not valid or can't be matched.",
            },
        ),
        ("https://nonjson-exception.example", "foo"),
    ),
)
def test_store_errors(url, expected, mockserver):
    result = _run(
        input_=url,
        mockserver=mockserver,
        cli_params=["--store-errors", "--dont-retry-errors"],
    )
    assert not result.returncode
    assert json.loads(result.stdout) == expected
