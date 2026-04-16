"""
Sample Python 2 script — used as migration fixture.
Demonstrates: print statements, unicode, dict methods, xrange, except syntax.
"""
import os
import sys


def process_records(records):
    """Process a list of record dicts and return summary."""
    result = {}
    for key, value in records.iteritems():
        if isinstance(value, unicode):
            result[key] = value.encode('utf-8')
        elif isinstance(value, (int, long)):
            result[key] = int(value)
        else:
            result[key] = value
    return result


def read_file(path):
    """Read lines from a file, strip whitespace."""
    lines = []
    try:
        f = open(path, 'r')
        for line in f:
            lines.append(line.strip())
        f.close()
    except IOError, e:
        print "Could not read file:", e
        return []
    return lines


def compute_squares(n):
    """Return a list of squares from 0 to n-1."""
    return [x * x for x in xrange(n)]


def find_duplicates(items):
    """Find duplicate items in a list."""
    seen = {}
    duplicates = []
    for item in items:
        if seen.has_key(item):
            duplicates.append(item)
        else:
            seen[item] = True
    return duplicates


def format_output(data):
    """Format data dict as a string."""
    parts = []
    for k in sorted(data.iterkeys()):
        parts.append('%s=%s' % (k, data[k]))
    return ', '.join(parts)


class DataProcessor(object):
    """Simple data processor class."""

    def __init__(self, name):
        self.name = unicode(name)
        self._cache = {}

    def process(self, key, value):
        if self._cache.has_key(key):
            print "Cache hit for", key
            return self._cache[key]
        result = value * 2
        self._cache[key] = result
        return result

    def clear(self):
        self._cache = {}
        print "Cache cleared"


if __name__ == '__main__':
    processor = DataProcessor('test')
    for i in xrange(5):
        print processor.process('key_%d' % i, i)
