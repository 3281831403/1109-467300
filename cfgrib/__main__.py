#
# Copyright 2017-2021 European Centre for Medium-Range Weather Forecasts (ECMWF).
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Authors:
#   Alessandro Amici - B-Open - https://bopen.eu
#

import json
import os.path
import typing as T

import click

# NOTE: imports are executed inside functions so missing dependencies don't break all commands


def handle_json(in_json):
    """
    Handle input json which can be a a json format string, or path to a json format file.
    Returns a dictionary of the json contents.
    """
    try:
        # Assume a json format string
        out_json = json.loads(in_json)
    except json.JSONDecodeError:
        # Then a json file
        with open(in_json, "r") as f:
            out_json = json.load(f)
    return out_json


@click.group()
def cfgrib_cli() -> None:
    pass


@cfgrib_cli.command("selfcheck")
def selfcheck() -> None:
    from .messages import eccodes_version

    print("Found: ecCodes v%s." % eccodes_version)
    print("Your system is ready.")


@cfgrib_cli.command("to_netcdf")
@click.argument("inpaths", nargs=-1)
@click.option("--outpath", "-o", default=None, help="Filename of the output netcdf file.")
@click.option(
    "--cdm", "-c", default=None, help="Coordinate model to translate the grib coordinates to."
)
@click.option(
    "--engine", "-e", default="cfgrib", help="xarray engine to use in xarray.open_dataset."
)
@click.option(
    "--backend-kwargs-json",
    "-b",
    default=None,
    help=(
        "Backend kwargs used in xarray.open_dataset."
        "Can either be a JSON format string or "
        "the path to JSON file"
    ),
)
@click.option(
    "--netcdf-kwargs-json",
    "-n",
    default=None,
    help=(
        "kwargs used xarray.to_netcdf when creating the netCDF file. "
        "Can either be a JSON format string or the path to JSON file. "
    ),
)
@click.option(
    "--var-encoding-json",
    "-v",
    default=None,
    help=(
        "encoding options to apply to all data variables in the dataset. "
        "Can either be a JSON format string or the path to JSON file. "
    ),
)
def to_netcdf(
    inpaths, outpath, cdm, engine, backend_kwargs_json, netcdf_kwargs_json, var_encoding_json
):  # type: (T.List[str], str, str, str, str, str, str) -> None
    import xarray as xr

    import cf2cdm

    # NOTE: noop if no input argument
    if len(inpaths) == 0:
        return

    if not outpath:
        outpath = os.path.splitext(inpaths[0])[0] + ".nc"

    if backend_kwargs_json is not None:
        backend_kwargs = handle_json(backend_kwargs_json)
    else:
        backend_kwargs = {}

    if len(inpaths) == 1:
        # avoid to depend on dask when passing only one file
        ds = xr.open_dataset(
            inpaths[0],
            engine=engine,
            backend_kwargs=backend_kwargs,
        )  # type: ignore
    else:
        ds = xr.open_mfdataset(
            inpaths,
            engine=engine,
            combine="by_coords",
            backend_kwargs=backend_kwargs,
        )  # type: ignore

    if cdm:
        coord_model = getattr(cf2cdm, cdm)
        ds = cf2cdm.translate_coords(ds, coord_model=coord_model)

    if netcdf_kwargs_json is not None:
        netcdf_kwargs = handle_json(netcdf_kwargs_json)
    else:
        netcdf_kwargs = {}

    if var_encoding_json is not None:
        var_encoding = handle_json(var_encoding_json)
        netcdf_kwargs.setdefault("encoding", {})
        for var in ds.data_vars:
            netcdf_kwargs["encoding"].setdefault(var, var_encoding)

    ds.to_netcdf(outpath, **netcdf_kwargs)


@cfgrib_cli.command("dump")
@click.argument("inpaths", nargs=-1)
@click.option("--variable", "-v", default=None)
@click.option("--cdm", "-c", default=None)
@click.option("--engine", "-e", default="cfgrib")
def dump(inpaths, variable, cdm, engine):
    # type: (T.List[str], str, str, str) -> None
    import xarray as xr

    import cf2cdm

    # NOTE: noop if no input argument
    if len(inpaths) == 0:
        return

    if len(inpaths) == 1:
        # avoid to depend on dask when passing only one file
        ds = xr.open_dataset(inpaths[0], engine=engine)  # type: ignore
    else:
        ds = xr.open_mfdataset(inpaths, engine=engine, combine="by_coords")  # type: ignore

    if cdm:
        coord_model = getattr(cf2cdm, cdm)
        ds = cf2cdm.translate_coords(ds, coord_model=coord_model)

    if variable:
        ds_or_da = ds[variable]  # type: ignore
    else:
        ds_or_da = ds  # type: ignore

    print(ds_or_da)


@cfgrib_cli.command("hybrid-pressure")
@click.argument("path", type=click.Path(exists=True))
@click.option("--member", "-m", required=True, help="Ensemble member number or label.")
@click.option("--level", "-h", "level", required=True, type=int, help="Hybrid half-level number h.")
@click.option("--date", type=int, default=None, help="Forecast reference date as YYYYMMDD.")
@click.option("--time", "data_time", type=int, default=None, help="Forecast reference time as HHMM.")
@click.option("--step", default=None, help="Forecast step range, e.g. 0 or 12.")
@click.option("--revision", "-r", type=int, default=None, help="Restrict to one shard revision.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the full evidence ledger as JSON.")
@click.option("--strict", is_flag=True, default=False, help="Exit with code 2 when evidence is incomplete.")
def hybrid_pressure(path, member, level, date, data_time, step, revision, as_json, strict):
    """Compute P = A + B*Ps for one hybrid half-level with full provenance."""
    from .hybrid import HybridArchive

    archive = HybridArchive.load(path)
    member_arg = int(member) if str(member).isdigit() else member
    reading = archive.query(
        member=member_arg,
        level=level,
        data_date=date,
        data_time=data_time,
        step=step,
        revision=revision,
    )

    if as_json:
        click.echo(reading.to_json())
    else:
        member_text = reading.member_label or reading.member
        click.echo("member=%s level=h%d status=%s" % (member_text, reading.level, reading.status))
        if reading.valid:
            click.echo(
                "P = %s + %s * %s = %r %s"
                % (reading.a, reading.b, reading.ps, reading.pressure, reading.pressure_units or "")
            )
        else:
            click.echo("pressure: unavailable (evidence gaps)")
        for role, evidence in sorted(reading.coefficient_evidence.items()):
            click.echo(
                "  coefficient %s: value=%r units=%s h=%s label=%s"
                % (role, evidence.value, evidence.units, evidence.level, evidence.label_status)
            )
            click.echo(
                "    table=%s message=%s #%d offset=%d shard=rev%s#order%s"
                % (
                    reading.coefficient_table_id,
                    evidence.location.path,
                    evidence.location.message_index,
                    evidence.location.offset,
                    evidence.shard.revision if evidence.shard is not None else "?",
                    evidence.shard.order if evidence.shard is not None else "?",
                )
            )
        if reading.surface_evidence is not None:
            surface = reading.surface_evidence
            click.echo("  surface Ps: value=%r units=%s" % (surface.value, surface.units))
            click.echo(
                "    location=%s message=#%d offset=%d shard=rev%s#order%s"
                % (
                    surface.location.path,
                    surface.location.message_index,
                    surface.location.offset,
                    surface.shard.revision if surface.shard is not None else "?",
                    surface.shard.order if surface.shard is not None else "?",
                )
            )
        if reading.calibration_shared:
            click.echo(
                "  calibration shared with: %s"
                % ", ".join(str(run.to_dict()) for run in reading.shared_with)
            )
        for gap in reading.gaps:
            click.echo("  GAP [%s] %s" % (gap.code, gap.message))

    if strict and not reading.valid:
        raise SystemExit(2)


if __name__ == "__main__":  # pragma: no cover
    cfgrib_cli()
