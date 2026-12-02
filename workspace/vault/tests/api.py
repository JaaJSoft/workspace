"""What the API test modules say the same way."""

JSON = "application/json"


def answer(response, *named):
    """What a client can tell from *response*: its status and its body.

    A refusal quotes the uuid the request named, so two requests naming two
    rows never answer the same bytes: *named* are blanked out before the two
    are compared.
    """
    content = response.content.decode()
    for value in named:
        content = content.replace(str(value), "<named>")
    return response.status_code, content
