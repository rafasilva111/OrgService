"""Minimal PostgreSQL ``ltree`` field.

Django does not ship an ``ltree`` field (it was never merged into the contrib
module), so we provide a small, dependency-free one:

  * maps to the native ``ltree`` type (indexable with GiST/GIN);
  * stores paths as ``"a.b.c"`` strings / lists of labels;
  * exposes ltree lookups:
      ``path__descendants="a.b"``   → rows whose path is strictly under "a.b"   (SQL ``<@``)
      ``path__ancestors="a.b.c"``   → rows that are ancestors of "a.b.c"        (SQL ``@>``)
      ``path__nlevel=3``            → rows at exactly depth 3                   (``nlevel()``)

Requires PostgreSQL with the ``ltree`` extension (see migrations:
``CreateExtension("ltree")``) for the native type and GiST indexing. On other
backends (SQLite, used by ``ENVIRONMENT=proto-dev``) the column is plain text and
the lookups fall back to equivalent string comparisons; :class:`LTreeGistIndex`
becomes an ordinary index there.
"""

from django.contrib.postgres.indexes import GistIndex
from django.db import models
from django.db.models import Index, Lookup


def _is_subpath_sql(child, parent):
    """SQL true when ``child`` equals ``parent`` or lies under it (text paths).

    Compares a prefix with ``substr`` rather than ``LIKE`` so ``_`` and ``%`` in
    labels are not treated as wildcards.
    """
    return f"({child} = {parent} OR substr({child}, 1, length({parent}) + 1) = {parent} || '.')"


class AncestorLookup(Lookup):
    """``path @> value`` — rows that are ancestors of ``value`` (incl. itself)."""

    lookup_name = "ancestors"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} @> {rhs}", [*lhs_params, *rhs_params]

    def as_sqlite(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        params = [*rhs_params, *lhs_params, *rhs_params, *lhs_params, *lhs_params]
        return _is_subpath_sql(rhs, lhs), params


class DescendantLookup(Lookup):
    """``path <@ value`` — rows whose path is below ``value`` (incl. itself)."""

    lookup_name = "descendants"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} <@ {rhs}", [*lhs_params, *rhs_params]

    def as_sqlite(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        params = [*lhs_params, *rhs_params, *lhs_params, *rhs_params, *rhs_params]
        return _is_subpath_sql(lhs, rhs), params


class NlevelLookup(Lookup):
    """``nlevel(path) = value`` — rows at a given depth."""

    lookup_name = "nlevel"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"nlevel({lhs}) = {rhs}", [*lhs_params, *rhs_params]

    def as_sqlite(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        sql = f"(length({lhs}) - length(replace({lhs}, '.', '')) + 1) = CAST({rhs} AS INTEGER)"
        return sql, [*lhs_params, *lhs_params, *rhs_params]


class LTreeField(models.Field):
    description = "PostgreSQL ltree materialized path"

    def db_type(self, connection):
        return "ltree" if connection.vendor == "postgresql" else "text"

    def from_db_value(self, value, expression, connection):
        return value  # plain string is enough for the skeleton

    def to_python(self, value):
        if value is None:
            return value
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return ".".join(value)
        raise ValueError(f"Invalid ltree value: {value!r}")

    def get_prep_value(self, value):
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            return ".".join(value)
        return str(value)


LTreeField.register_lookup(AncestorLookup)
LTreeField.register_lookup(DescendantLookup)
LTreeField.register_lookup(NlevelLookup)


class LTreeGistIndex(GistIndex):
    """GiST index on an ltree column that degrades to a plain index elsewhere.

    PostgreSQL gets ``USING gist (... gist_ltree_ops)``; other backends get an
    ordinary index on the same fields, since they support neither GiST nor the
    operator class.
    """

    def create_sql(self, model, schema_editor, using="", **kwargs):
        if schema_editor.connection.vendor == "postgresql":
            return super().create_sql(model, schema_editor, using=using, **kwargs)
        plain = Index(fields=self.fields, name=self.name)
        return plain.create_sql(model, schema_editor, **kwargs)
