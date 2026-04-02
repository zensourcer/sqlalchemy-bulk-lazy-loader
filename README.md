# sqlalchemy-bulk-lazy-loader

A Bulk Lazy Loader for SQLAlchemy 2.0 that solves the N+1 query problem.

Ported from [operator/sqlalchemy_bulk_lazy_loader](https://github.com/operator/sqlalchemy_bulk_lazy_loader) (v0.10.0, SQLAlchemy 1.4) to SQLAlchemy 2.0.

> **Note:** This port was vibe coded by Claude (Anthropic) as part of the [Squeakquel 2.0](https://github.com/zensourcer/zensourcer) SQLAlchemy upgrade.

## How it works

When a relationship with `lazy="bulk"` is accessed on one model instance, the loader scans the SQLAlchemy session for ALL other loaded instances of the same model type and batch-loads the relationship for all of them in a single `IN` query. This gives you lazy loading semantics (only load what you access) with eager loading performance (one query instead of N).

## Usage

```python
from sqlalchemy_bulk_lazy_loader import BulkLazyLoader

# Register before defining models
BulkLazyLoader.register_loader()

# Use in your models
class Parent(Base):
    children = relationship("Child", lazy="bulk")
```

## Install

```bash
pip install sqlalchemy-bulk-lazy-loader
```

## Requirements

- SQLAlchemy >= 2.0

## License

MIT (same as original)
