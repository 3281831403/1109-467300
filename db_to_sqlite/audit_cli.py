import json

import click
from sqlalchemy import create_engine

from .audit import Infeasible, build_scenarios, results_as_json


def _parse_quota(values):
    limits = {}
    for value in values:
        if "=" not in value:
            raise click.BadParameter(
                "quota must look like table_name=row_count, got {!r}".format(value)
            )
        table, raw_count = value.split("=", 1)
        table = table.strip()
        try:
            count = int(raw_count)
        except ValueError:
            raise click.BadParameter(
                "quota count for {!r} must be an integer".format(table)
            )
        if count < 0:
            raise click.BadParameter(
                "quota count for {!r} must be non-negative".format(table)
            )
        limits[table] = count
    if not limits:
        raise click.BadParameter("at least one --quota is required")
    return limits


@click.command(name="audit-sample")
@click.version_option()
@click.argument("connection")
@click.argument("path", type=click.Path(exists=False), required=True)
@click.option("--order-table", required=True, help="Candidate order table")
@click.option("--score-column", required=True, help="Priority score column")
@click.option("--merchant-column", required=True, help="Merchant grouping column")
@click.option(
    "--rank-column",
    default=None,
    help="Optional column defining the given candidate order for score ties",
)
@click.option(
    "--quota",
    multiple=True,
    required=True,
    help="Per-table row quota, e.g. contracts=1; may be repeated",
)
@click.option(
    "--force-order",
    multiple=True,
    help="Order key for a forced-in what-if scenario; may be repeated",
)
@click.option(
    "--json",
    "emit_json",
    is_flag=True,
    help="Print the baseline and forced scenarios as JSON",
)
def audit_sample(
    connection,
    path,
    order_table,
    score_column,
    merchant_column,
    rank_column,
    quota,
    force_order,
    emit_json,
):
    """Build a foreign-key-complete audit sample inside PATH.

    CONNECTION is a SQLAlchemy connection string. The baseline batch maximises
    total priority score under the shared row quotas; each --force-order adds
    a what-if scenario constrained to include that order.
    """
    limits = _parse_quota(quota)
    if connection.startswith("postgres://"):
        connection = connection.replace("postgres://", "postgresql://")
    engine = create_engine(connection)
    with engine.connect() as db_connection:
        try:
            results = build_scenarios(
                db_connection,
                sqlite_path=path,
                order_table=order_table,
                score_column=score_column,
                merchant_column=merchant_column,
                limits=limits,
                rank_column=rank_column,
                force_orders=force_order,
            )
        except Infeasible as exc:
            raise click.ClickException(str(exc))
        except ValueError as exc:
            raise click.ClickException(str(exc))

    if emit_json:
        click.echo(results_as_json(results))
    else:
        for scenario in results:
            if not scenario.feasible:
                click.echo(
                    "{}: infeasible ({})".format(scenario.name, scenario.reason)
                )
                continue
            click.echo(
                "{}: score={} orders={} usage={}".format(
                    scenario.name,
                    scenario.total_score,
                    ",".join(str(key) for key in scenario.selected_keys),
                    json.dumps(scenario.quota_usage, sort_keys=True),
                )
            )
            if scenario.score_delta is not None:
                click.echo(
                    "  score_delta={} orders_in={} orders_out={}".format(
                        scenario.score_delta,
                        scenario.added_orders,
                        scenario.removed_orders,
                    )
                )


if __name__ == "__main__":
    audit_sample()
