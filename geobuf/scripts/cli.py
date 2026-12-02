"""
Pygeobuf's command line interface.

`geobuf encode` and `geobuf decode` read and write to the standard IO
streams.

  $ geobuf encode < foo.json > foo.pbf
  $ geobuf decode < foo.pbf > bar.json

`geobuf slice-ring` cuts one original polygon ring out of a sealed archive
and writes a standalone LineString Geobuf for a handheld:

  $ geobuf slice-ring archive.pbf --start 3 --edges 2 > piece.pbf
  $ geobuf decode < piece.pbf

`geobuf index` prints the structural ring index without decoding every
ring into coordinate tables.
"""


import json
import logging
import sys

import click

import geobuf
from geobuf.slicing import ArchiveIndex, SliceError, index_info, slice_ring_info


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
def encode(precision, with_z):
    """Given GeoJSON on stdin, writes a geobuf file to stdout."""
    logger = logging.getLogger('geobuf')
    stdin = click.get_text_stream('stdin')
    sink = click.get_binary_stream('stdout')
    try:
        data = json.load(stdin)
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
def decode():
    """Given a Geobuf byte string on stdin, write a GeoJSON feature
    collection to stdout."""
    logger = logging.getLogger('geobuf')
    stdin = click.get_binary_stream('stdin')
    sink = click.get_text_stream('stdout')
    try:
        pbf = stdin.read()
        data = geobuf.decode(pbf)
        json.dump(data, sink)
        sys.exit(0)
    except Exception:
        logger.exception("Failed. Exception caught")
        sys.exit(1)


@cli.command(short_help="Slice one original ring into a standalone LineString.")
@click.argument('archive', type=click.Path(exists=True, dir_okay=False))
@click.option('--feature', type=int, default=0,
              help="Zero-based feature index.")
@click.option('--feature-id', default=None,
              help="Feature id; combine with --occurrence.")
@click.option('--occurrence', type=int, default=0,
              help="Which feature with --feature-id (first is 0).")
@click.option('--polygon', type=int, default=0,
              help="Zero-based polygon index inside the feature.")
@click.option('--ring', type=int, default=0,
              help="Zero-based original ring index inside the polygon.")
@click.option('--start', type=int, default=0,
              help="Zero-based stored vertex index to start on.")
@click.option('--direction', type=click.Choice(
    ['forward', 'reverse', '1', '-1'], case_sensitive=False), default='forward',
              help="Walk the ring forward or reverse.")
@click.option('--edges', type=int, default=1,
              help="How many ring edges to walk.")
@click.option('--checkpoint-interval', type=int, default=64,
              help="Vertices between sparse index checkpoints.")
def slice_ring(archive, feature, feature_id, occurrence, polygon, ring, start,
               direction, edges, checkpoint_interval):
    """Write a standalone LineString Geobuf slice to stdout.

    The archive is left untouched.  If --feature-id is used, --occurrence
    selects among features sharing that id.
    """
    logger = logging.getLogger('geobuf')
    sink = click.get_binary_stream('stdout')
    try:
        result = slice_ring_info(
            archive, feature=feature, feature_id=feature_id,
            occurrence=occurrence, polygon=polygon, ring=ring,
            start=start, direction=direction, edges=edges,
            checkpoint_interval=checkpoint_interval)
        sink.write(result.data)
        sys.exit(0)
    except SliceError as error:
        logger.error("%s", error)
        sys.exit(1)
    except Exception:
        logger.exception("Failed. Exception caught")
        sys.exit(1)


@cli.command(short_help="Print the structural ring index of a sealed archive.")
@click.argument('archive', type=click.Path(exists=True, dir_okay=False))
@click.option('--checkpoint-interval', type=int, default=64,
              help="Vertices between sparse index checkpoints.")
@click.option('--json-output', is_flag=True, default=False,
              help="Print the index as JSON.")
def index(archive, checkpoint_interval, json_output):
    """Build the sparse index once and report the rings it found."""
    logger = logging.getLogger('geobuf')
    try:
        index_object = ArchiveIndex.from_path(archive, checkpoint_interval=checkpoint_interval)
        if json_output:
            click.echo(json.dumps(index_info(index_object, checkpoint_interval=checkpoint_interval),
                                  indent=2))
        else:
            click.echo("dimensions=%d precision=%d features=%d rings=%d checkpoints=%d"
                       % (index_object.dimensions, index_object.precision,
                          len(index_object.features), len(index_object.rings),
                          index_object.checkpoint_count))
            for item in index_object.rings:
                click.echo("feature=%d id=%r polygon=%d ring=%d vertices=%d "
                           "first=%r bytes=%d..%d scalars=%d..%d checkpoints=%d"
                           % (item.feature_index, item.feature_id,
                              item.polygon_index, item.ring_index,
                              item.vertex_count, item.first_coord,
                              item.byte_start, item.byte_end,
                              item.scalar_start, item.scalar_end,
                              len(item.checkpoints)))
        sys.exit(0)
    except SliceError as error:
        logger.error("%s", error)
        sys.exit(1)
    except Exception:
        logger.exception("Failed. Exception caught")
        sys.exit(1)
