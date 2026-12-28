"""Small SQL identifier and source-expression helpers for DuckDB adapters."""


def identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def text_expression(alias: str, column: str) -> str:
    return f"NULLIF(TRIM({alias}.{identifier(column)}), '')"


def date_expression(alias: str, column: str) -> str:
    value = text_expression(alias, column)
    return f"COALESCE(TRY_CAST({value} AS DATE), TRY_CAST({value} AS TIMESTAMP)::DATE)"
