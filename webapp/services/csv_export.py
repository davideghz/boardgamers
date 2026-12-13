"""CSV exports opened in Excel or LibreOffice: user text must not run as a formula."""
import csv
import re

_FORMULA_START = ('=', '+', '-', '@', '\t', '\r', '\n')
# Phone numbers and other plain numbers start with + or - but can't be formulas
_PLAIN_NUMBER = re.compile(r'[+-]?[\d .,()]*\d[\d .,()]*')


def neutralize(value):
    """`value` with a leading ' when a spreadsheet would read it as a formula."""
    if not isinstance(value, str) or not value:
        return value
    if _PLAIN_NUMBER.fullmatch(value):
        return value
    if value.startswith(_FORMULA_START) or value.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


class _SafeWriter:
    def __init__(self, f):
        self._writer = csv.writer(f)

    def writerow(self, row):
        return self._writer.writerow([neutralize(value) for value in row])

    def writerows(self, rows):
        for row in rows:
            self.writerow(row)


def writer(f):
    """A csv.writer whose rows go through neutralize()."""
    return _SafeWriter(f)
