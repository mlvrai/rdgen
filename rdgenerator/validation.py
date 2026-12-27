"""What a build may be given. One set of rules for the web form and the JSON API.

The values travel to the workflows, which write them with sed into Rust, Dart, C++, TOML, RPM and
shell sources. So a field names the characters it accepts; quotes, $, `, \\, |, &, ;, <, >, { and }
are never among them (.github/actions/decrypt-secrets refuses these too). No field may hold a
control character: a newline would add a variable of its own to the environment of the runner.
"""
import re

# line separators of Unicode included
_CONTROL = re.compile('[\x00-\x1f\x7f-\x9f\u2028\u2029]')

_NAME = r'\w[\w .,:/()+@#!-]*'
_HOST = r'(?:[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?'
_PATH = r'(?:[/?#](?:[A-Za-z0-9._~/?#@:+,=-]|%[0-9A-Fa-f]{2})*)?'
_KEY = r'[A-Za-z0-9+/_][A-Za-z0-9+/=_-]*'
_URL = r'https?://' + _HOST + _PATH

_NAME_HINT = "Use letters, digits, spaces and . , : / ( ) + @ # ! _ - only; start with a letter or a digit."
_URL_HINT = "Enter an address such as https://example.com/page, without quotes, spaces or any of $ & ; | \\ < >."

# field: (longest value, pattern of the whole value or None, what to tell the user)
_RULES = {
    'exename': (100, None, ''),  # views.py turns everything but letters, digits, _ and - into _
    'appname': (100, _NAME, _NAME_HINT),
    'compname': (100, _NAME, _NAME_HINT),
    'androidappid': (150, r'[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+', "Enter an id such as com.example.client."),
    'serverIP': (260, _HOST, "Enter a host name or an IP address."),
    'serverPort': (5, r'[1-9][0-9]*', "Enter a port number from 1 to 65532."),
    'key': (200, _KEY, "Enter the public key of the server (base64)."),
    'apiServer': (300, r'(?:https?://)?' + _HOST + _PATH, _URL_HINT),
    'urlLink': (300, _URL, _URL_HINT),
    'downloadLink': (300, _URL, _URL_HINT),
    'update_public_key': (200, _KEY, "Enter an ed25519 public key (base64 or hex)."),
    'app_version': (40, r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?', "Enter a version such as 1.5.3 or 1.5.3+078."),
    # these two never leave the base64 of custom_.txt, or the server
    'permanentPassword': (200, None, ''),
    'sh_secret_field': (500, None, ''),
}
_COMPILED = {field: (limit, re.compile(pattern) if pattern else None, hint)
             for field, (limit, pattern, hint) in _RULES.items()}
FIELDS = tuple(_RULES)


def clean_value(field, value):
    """Return the value to use for a field of FIELDS, '' when it is blank. ValueError says what is wrong."""
    if value is None:
        return ''
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)  # {"serverPort": 21116}
    if not isinstance(value, str):
        raise ValueError("Must be a string.")
    limit, pattern, hint = _COMPILED[field]
    if _CONTROL.search(value):
        raise ValueError("Must not contain line breaks or other control characters.")
    if pattern:
        value = value.strip()
    if len(value) > limit:
        raise ValueError(f"Must not be longer than {limit} characters.")
    if value and pattern and not pattern.fullmatch(value):
        raise ValueError(hint)
    # the workflows derive three more ports from this one
    if value and field == 'serverPort' and not 1 <= int(value) <= 65532:
        raise ValueError(hint)
    return value
