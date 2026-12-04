def callback(message):
    return message.replace(
        b"Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>",
        b""
    )
