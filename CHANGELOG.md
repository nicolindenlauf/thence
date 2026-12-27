# Changelog

What changes for you with each version. Until 1.0, a version that can break something gets a new second number, as 0.2.0 does.

## [0.2.1] - 2026-12-27

### Fixed

- **A text that begins and ends with a placeholder**, such as `${asked.id}|${asked.day}`, failed as an invalid expression when the source ran.

## [0.2.0] - 2026-12-26

### Removed

- **The `lua` format.** It could only read modules that are a single table, and few on wikis are. If you use it, your source files can stay as
  they are: save [lua.py](https://github.com/nicolindenlauf/thence/blob/v0.1.0/src/thence/lua.py) from 0.1.0 in your app, and add its reader
  as an [adapter](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/adapters.md), with `adapters={"lua": Reader(read_lua, text=True)}`.

### Changed

- **A mistake in an `each` query** is reported when the files are loaded, not only when the source runs. Statements that aren't queries, such
  as `delete … returning`, are refused.
- **`Sources.ordered`** can put sources that don't need each other in another order than before.
- **A new dependency:** [sqlglot](https://pypi.org/project/sqlglot/) reads the queries.

### Fixed

- **Sources could run in the wrong order.** Thence missed tables in queries such as `select id from public.product`, and took names in texts
  and comments for tables.
- **The report's `unused` lacked fields** that have the same name as a word in a constant text or a regular expression.

## [0.1.0] - 2026-12-26

The first release.

[0.2.1]: https://github.com/nicolindenlauf/thence/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/nicolindenlauf/thence/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/nicolindenlauf/thence/releases/tag/v0.1.0
