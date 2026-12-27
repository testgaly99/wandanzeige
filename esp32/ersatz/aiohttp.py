"""Attrappe: nur die Namen. Das echte Netz folgt und ersetzt diese Datei."""


class ClientError(Exception):
    pass


class WSServerHandshakeError(ClientError):
    pass


def ClientTimeout(**k):
    return k


class ClientSession:
    async def close(self):
        pass


class WSMsgType:
    TEXT = 1
