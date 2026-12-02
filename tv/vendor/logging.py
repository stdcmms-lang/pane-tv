# The TV's Python 2.7 ships without the standard `logging` module, which
# websocket-client imports. This stand-in covers what it uses: errors and
# warnings go to stderr, debug output is dropped.

import sys

DEBUG, INFO, WARNING, ERROR = 10, 20, 30, 40


class Handler(object):
    def emit(self, record):
        pass


class NullHandler(Handler):
    pass


class StreamHandler(Handler):
    pass


class Logger(object):
    def __init__(self, name):
        self.name = name
        self.level = WARNING

    def addHandler(self, handler):
        pass

    def setLevel(self, level):
        self.level = level

    def isEnabledFor(self, level):
        return level >= self.level

    def _write(self, level, label, msg):
        if level >= self.level:
            sys.stderr.write("%s %s: %s\n" % (self.name, label, msg))

    def debug(self, msg, *args):
        self._write(DEBUG, "debug", msg)

    def info(self, msg, *args):
        self._write(INFO, "info", msg)

    def warning(self, msg, *args):
        self._write(WARNING, "warning", msg)

    def error(self, msg, *args):
        self._write(ERROR, "error", msg)


_loggers = {}


def getLogger(name=None):
    if name not in _loggers:
        _loggers[name] = Logger(name)
    return _loggers[name]
