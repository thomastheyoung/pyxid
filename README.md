# pyxid

Python port of [rs/xid](https://github.com/rs/xid), providing globally unique, k-sortable 12-byte identifiers with a canonical base32 string representation.

## Installation

```
pip install pyxid
```

or from source:

```
pip install .
```

## Usage

```python
import pyxid

identifier = pyxid.new()
print(identifier)              # base32 string
print(identifier.time())       # datetime
print(identifier.machine())    # machine bytes
print(identifier.pid())        # pid as int
print(identifier.counter())    # counter as int
```

See the test suite for additional examples, including JSON and SQL helpers.
