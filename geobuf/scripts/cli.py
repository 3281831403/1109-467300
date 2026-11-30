"""
Pygeobuf's command line interface.

`geobuf encode` and `geobuf decode` read and write to the standard IO
streams.

  $ geobuf encode < foo.json > foo.pbf
  $ geobuf decode < foo.pbf > bar.json

"""


import json
import logging
import sys

import click

import geobuf


logging.basicConfig(stream=sys.stderr, level=logging.INFO)


def print_version(ctx, param, value):
    """Print module version and exit."""
    if not value or ctx.resilient_parsing:
        return
    click.echo(geobuf.__version__)
    ctx.exit()


@click.group(help="Pygeobuf command line interface.")
@click.option('--version', is_flag=True, callback=print_version,
              expose_value=False, is_eager=True,
              help="Print Pygeobuf version.")
def cli():
    """Create a context for this command group."""


@cli.command(short_help="Encode a GeoJSON feature collection.")
@click.option('--precision', type=int, default=6,
              help="Decimal encoding precision of coordinates.")
@click.option('--with-z/--without-z', default=False,
              help="Encode Z coordinate values as well as X, Y.")
@click.option('--sidecar', type=click.Path(dir_okay=False), default=None,
              help="Also write a height sidecar JSON file.  The Geobuf "
                   "payload remains a plain 2D file.")
def encode(precision, with_z, sidecar):
    """Given GeoJSON on stdin, writes a geobuf file to stdout."""
    logger = logging.getLogger('geobuf')
    stdin = click.get_text_stream('stdin')
    sink = click.get_binary_stream('stdout')
    try:
        data = json.load(stdin)
        if sidecar:
            # --with-z is accepted for symmetry, but sidecar mode always emits
            # the interoperable 2D payload and puts all extra ordinates in the
            # sidecar.
            pbf, height_sidecar = geobuf.encode(
                data,
                precision if precision >= 0 else 6,
                2,
                sidecar=True)
            with open(sidecar, 'wb') as stream:
                stream.write(height_sidecar)
        else:
            pbf = geobuf.encode(
                data,
                precision if precision >= 0 else 6,
                3 if with_z else 2)
        sink.write(pbf)
        sys.exit(0)
    except Exception:
        logger.exception("Failed. Exception caught")
        sys.exit(1)


@cli.command(short_help="Decode a Geobuf byte string.")
@click.option('--sidecar', type=click.Path(dir_okay=False), default=None,
              help="Height sidecar JSON to restore after legacy 2D decoding.")
def decode(sidecar):
    """Given a Geobuf byte string on stdin, write a GeoJSON feature
    collection to stdout."""
    logger = logging.getLogger('geobuf')
    stdin = click.get_binary_stream('stdin')
    sink = click.get_text_stream('stdout')
    try:
        pbf = stdin.read()
        data = geobuf.decode(pbf, sidecar=sidecar)
        json.dump(data, sink)
        sys.exit(0)
    except Exception:
        logger.exception("Failed. Exception caught")
        sys.exit(1)
