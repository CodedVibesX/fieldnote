# Fieldnote browser runtime

This directory contains unmodified distribution files from [Pyodide 0.29.3](https://github.com/pyodide/pyodide/tree/0.29.3) and its SQLite package. See [the distribution](https://www.npmjs.com/package/pyodide/v/0.29.3), the [source code and build recipes](https://github.com/pyodide/pyodide/tree/0.29.3), [Python](https://github.com/python/cpython) and [SQLite](https://sqlite.org/). The included license files cover Pyodide and Python. The SQLite package matches the SHA256 digest in the Pyodide lock file.

The hosted example runs the original engine in a Web Worker. Each page starts with a fresh database in memory. Refreshing the page clears the session. The main branch contains the original local server and tests.
