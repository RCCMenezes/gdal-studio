from __future__ import annotations

import json
import gzip
from pathlib import Path
import re
import tempfile
from uuid import uuid4

import dash
from dash import Input, Output, State, callback, ctx, dash_table, dcc, html, no_update
from dash.exceptions import MissingCallbackContextException
import plotly.graph_objects as go

from api_catalog import catalog_categories, filter_catalog
from gdal_service import (
    GDAL_AVAILABLE,
    MAX_UPLOAD_BYTES,
    DatasetResult,
    combined_vector_figure,
    export_feature_groups_gpkg,
    inspect_uploads_with_osm,
    inspect_uploads,
    set_map_layers,
)
from operations_service import (
    BAND_PRESETS,
    RASTER_CALCULATIONS,
    VECTOR_FORMATS,
    raster_calculate,
    raster_clip,
    raster_convert,
    raster_mosaic,
    raster_reproject,
    spectral_composite,
    vector_clip,
    vector_convert,
    vector_filter,
    vector_reproject,
)

VECTOR_FORMAT_OPTIONS = [
    {"label": config["label"], "value": driver}
    for driver, config in VECTOR_FORMATS.items()
]

MAX_CACHED_ANALYSES = 8
ANALYSIS_DOWNLOAD_CACHE_DIR = (
    Path(tempfile.gettempdir()) / "gdal-studio-analysis-cache"
)
ANALYSIS_DOWNLOAD_FILENAMES = {
    "overview": "visao_geral.gpkg",
    "intersections": "intersecoes.gpkg",
    "unmatched_points": "enderecos_sem_poligono.gpkg",
    "unmatched_polygons": "poligonos_sem_endereco.gpkg",
}


def cache_analysis_downloads(
    download_layers: dict[str, dict[str, list[dict]]] | None,
) -> str | None:
    if not download_layers:
        return None
    token = uuid4().hex
    ANALYSIS_DOWNLOAD_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = ANALYSIS_DOWNLOAD_CACHE_DIR / f"{token}.json.gz"
    with gzip.open(cache_path, "wt", encoding="utf-8") as cache_file:
        json.dump(download_layers, cache_file, ensure_ascii=False, default=str)

    cached_files = sorted(
        ANALYSIS_DOWNLOAD_CACHE_DIR.glob("*.json.gz"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for expired_path in cached_files[MAX_CACHED_ANALYSES:]:
        expired_path.unlink(missing_ok=True)
    return token


def get_cached_analysis_downloads(
    token: str | None,
) -> dict[str, dict[str, list[dict]]] | None:
    if not token or not re.fullmatch(r"[0-9a-f]{32}", token):
        return None
    cache_path = ANALYSIS_DOWNLOAD_CACHE_DIR / f"{token}.json.gz"
    if not cache_path.is_file():
        return None
    with gzip.open(cache_path, "rt", encoding="utf-8") as cache_file:
        return json.load(cache_file)


def upload_prompt(title: str, formats: str, multiple: bool = False):
    action = "Selecionar arquivos" if multiple else "Selecionar arquivo"
    return html.Div(
        [
            html.Strong(title),
            html.Small(formats),
            html.Span(action, className="upload-action"),
        ],
        className="tool-upload-content",
    )


def empty_figure(message: str = "Carregue um dataset para começar") -> go.Figure:
    figure = go.Figure()
    figure.add_annotation(
        text=message,
        x=0.5,
        y=0.5,
        xref="paper",
        yref="paper",
        showarrow=False,
        font={"size": 18, "color": "#5d6b66"},
    )
    figure.update_layout(
        template="plotly_white",
        margin={"l": 24, "r": 24, "t": 48, "b": 24},
        xaxis={"visible": False},
        yaxis={"visible": False},
    )
    return figure


def metric(label: str, value: str) -> html.Div:
    return html.Div(
        [html.Span(label, className="metric-label"), html.Strong(value)],
        className="metric",
    )


def summary_cards(result: DatasetResult) -> list[html.Div]:
    return [
        metric("Tipo", result.kind),
        metric("Driver", result.driver),
        metric("Dimensão", result.dimensions),
        metric("Referência", result.srs_name or "Não definida"),
    ]


def layer_control(component_id: str):
    return dcc.Checklist(
        id=component_id,
        options=[
            {"label": "Polígonos", "value": "polygons"},
            {"label": "Ruas", "value": "roads"},
            {"label": "Endereços", "value": "addresses"},
        ],
        value=["polygons", "roads", "addresses"],
        inline=True,
        className="layer-control",
    )


def analytical_map_tab(
    label: str,
    value: str,
    graph_id: str,
    layers_id: str,
    tab_id: str,
    download_button_id: str,
):
    return dcc.Tab(
        id=tab_id,
        label=label,
        value=value,
        children=html.Div(
            [
                html.Div(
                    [
                        layer_control(layers_id),
                        dcc.Loading(
        html.Button(
            "Descarregar GPKG",
            id=download_button_id,
            n_clicks=0,
            disabled=True,
            className="map-download-button",
        ),
        type="circle",
    ),
                    ],
                    className="map-controls",
                ),
                dcc.Loading(
                    dcc.Graph(
                        id=graph_id,
                        figure=empty_figure(),
                        config={"displaylogo": False},
                        responsive=True,
                        style={"height": "720px", "width": "100%"},
                    ),
                    type="circle",
                ),
            ],
            className="map-tab-body",
        ),
    )


def vector_convert_tab():
    return dcc.Tab(
        label="Converter",
        value="vector-convert",
        children=html.Div(
            [
                html.P(
                    "Converte datasets vetoriais preservando camadas, atributos e CRS.",
                    className="tool-description",
                ),
                dcc.Upload(
                    id="vector-convert-upload",
                    children=upload_prompt(
                        "Dataset vetorial de entrada",
                        "GPKG, GeoJSON, Shapefile completo/ZIP, KML, GML ou FGB",
                        True,
                    ),
                    accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip,.kml,.gml,.fgb",
                    multiple=True,
                    className="tool-upload",
                ),
                dcc.Dropdown(
                    id="vector-convert-format",
                    options=VECTOR_FORMAT_OPTIONS,
                    value="GPKG",
                    clearable=False,
                ),
                html.Button(
                    "Converter e descarregar",
                    id="run-vector-convert",
                    className="tool-button",
                ),
                html.Div(id="vector-convert-status", className="status"),
                dcc.Download(id="vector-convert-download"),
            ],
            className="tool-body",
        ),
    )


def raster_convert_tab():
    return dcc.Tab(
        label="Converter",
        value="raster-convert",
        children=html.Div(
            [
                html.P(
                    "Converte um raster para GeoTIFF comprimido ou Cloud Optimized GeoTIFF.",
                    className="tool-description",
                ),
                dcc.Upload(
                    id="raster-convert-upload",
                    children=upload_prompt(
                        "Raster de entrada", "GeoTIFF, JPEG 2000 ou VRT"
                    ),
                    accept=".tif,.tiff,.jp2,.vrt",
                    multiple=False,
                    className="tool-upload",
                ),
                dcc.Dropdown(
                    id="raster-convert-format",
                    options=[
                        {"label": "GeoTIFF", "value": "GTiff"},
                        {"label": "Cloud Optimized GeoTIFF", "value": "COG"},
                    ],
                    value="COG",
                    clearable=False,
                ),
                html.Button(
                    "Converter e descarregar",
                    id="run-raster-convert",
                    className="tool-button",
                ),
                html.Div(id="raster-convert-status", className="status"),
                dcc.Download(id="raster-convert-download"),
            ],
            className="tool-body",
        ),
    )


def raster_mosaic_tab():
    return dcc.Tab(
        label="Mosaico",
        value="raster-mosaic",
        children=html.Div(
            [
                html.P(
                    "Combina dois ou mais rasters numa única cobertura.",
                    className="tool-description",
                ),
                dcc.Upload(
                    id="raster-mosaic-upload",
                    children=upload_prompt(
                        "Rasters do mosaico",
                        "Selecione dois ou mais GeoTIFF, JPEG 2000 ou VRT",
                        True,
                    ),
                    accept=".tif,.tiff,.jp2,.vrt",
                    multiple=True,
                    className="tool-upload",
                ),
                html.Div(
                    [
                        dcc.Dropdown(
                            id="raster-mosaic-format",
                            options=[
                                {"label": "GeoTIFF", "value": "GTiff"},
                                {"label": "Cloud Optimized GeoTIFF", "value": "COG"},
                            ],
                            value="COG",
                            clearable=False,
                        ),
                        dcc.Dropdown(
                            id="raster-mosaic-resampling",
                            options=[
                                {"label": "Vizinho mais próximo", "value": "near"},
                                {"label": "Bilinear", "value": "bilinear"},
                                {"label": "Cúbica", "value": "cubic"},
                                {"label": "Lanczos", "value": "lanczos"},
                                {"label": "Média", "value": "average"},
                            ],
                            value="near",
                            clearable=False,
                        ),
                    ],
                    className="tool-grid",
                ),
                html.Button(
                    "Criar mosaico e descarregar",
                    id="run-raster-mosaic",
                    className="tool-button",
                ),
                html.Div(id="raster-mosaic-status", className="status"),
                dcc.Download(id="raster-mosaic-download"),
            ],
            className="tool-body",
        ),
    )


def raster_calculate_tab():
    return dcc.Tab(
        label="Álgebra",
        value="raster-calculate",
        children=html.Div(
            [
                html.P(
                    "Calcula dois rasters alinhados. A saída é Float32 com NoData -9999.",
                    className="tool-description",
                ),
                html.Div(
                    [
                        dcc.Upload(
                            id="raster-calc-a-upload",
                            children=upload_prompt(
                                "Raster A", "GeoTIFF, JPEG 2000 ou VRT"
                            ),
                            accept=".tif,.tiff,.jp2,.vrt",
                            multiple=False,
                            className="tool-upload",
                        ),
                        dcc.Upload(
                            id="raster-calc-b-upload",
                            children=upload_prompt(
                                "Raster B", "GeoTIFF, JPEG 2000 ou VRT"
                            ),
                            accept=".tif,.tiff,.jp2,.vrt",
                            multiple=False,
                            className="tool-upload",
                        ),
                    ],
                    className="tool-grid",
                ),
                dcc.Dropdown(
                    id="raster-calculation",
                    options=[
                        {"label": config[1], "value": key}
                        for key, config in RASTER_CALCULATIONS.items()
                    ],
                    value="normalized_difference",
                    clearable=False,
                ),
                html.Button(
                    "Calcular e descarregar",
                    id="run-raster-calculate",
                    className="tool-button",
                ),
                html.Div(id="raster-calculate-status", className="status"),
                dcc.Download(id="raster-calculate-download"),
            ],
            className="tool-body",
        ),
    )


def vector_reproject_tab():
    return dcc.Tab(
        label="Reprojetar",
        value="vector-reproject",
        children=html.Div(
            [
                html.P(
                    "Transforma todas as camadas para outro sistema de referência.",
                    className="tool-description",
                ),
                dcc.Upload(
                    id="vector-reproject-upload",
                    children=upload_prompt(
                        "Dataset vetorial de entrada",
                        "GPKG, GeoJSON, Shapefile completo/ZIP, KML, GML ou FGB",
                        True,
                    ),
                    accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip,.kml,.gml,.fgb",
                    multiple=True,
                    className="tool-upload",
                ),
                html.Div(
                    [
                        dcc.Input(
                            id="vector-target-srs",
                            value="EPSG:3763",
                            placeholder="CRS de destino",
                            className="tool-input",
                        ),
                        dcc.Dropdown(
                            id="vector-reproject-format",
                            options=VECTOR_FORMAT_OPTIONS,
                            value="GPKG",
                            clearable=False,
                        ),
                    ],
                    className="tool-grid",
                ),
                html.Button(
                    "Reprojetar e descarregar",
                    id="run-vector-reproject",
                    className="tool-button",
                ),
                html.Div(id="vector-reproject-status", className="status"),
                dcc.Download(id="vector-reproject-download"),
            ],
            className="tool-body",
        ),
    )


def vector_clip_tab():
    return dcc.Tab(
        label="Recorte espacial",
        value="vector-clip",
        children=html.Div(
            [
                html.P(
                    "Recorta um dataset vetorial usando outra camada como máscara.",
                    className="tool-description",
                ),
                html.Div(
                    [
                        dcc.Upload(
                            id="vector-clip-upload",
                            children=upload_prompt(
                                "Vetor de entrada",
                                "GPKG, GeoJSON, Shapefile completo/ZIP, KML, GML ou FGB",
                                True,
                            ),
                            accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip,.kml,.gml,.fgb",
                            multiple=True,
                            className="tool-upload",
                        ),
                        dcc.Upload(
                            id="vector-clip-mask-upload",
                            children=upload_prompt(
                                "Máscara vetorial",
                                "GPKG, GeoJSON ou Shapefile completo/ZIP",
                                True,
                            ),
                            accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip",
                            multiple=True,
                            className="tool-upload",
                        ),
                    ],
                    className="tool-grid",
                ),
                dcc.Dropdown(
                    id="vector-clip-format",
                    options=VECTOR_FORMAT_OPTIONS,
                    value="GPKG",
                    clearable=False,
                ),
                html.Button(
                    "Recortar e descarregar",
                    id="run-vector-clip",
                    className="tool-button",
                ),
                html.Div(id="vector-clip-status", className="status"),
                dcc.Download(id="vector-clip-download"),
            ],
            className="tool-body",
        ),
    )


def raster_reproject_tab():
    return dcc.Tab(
        label="Reprojetar",
        value="raster-reproject",
        children=html.Div(
            [
                html.P(
                    "Reprojeta um raster e permite definir resolução e reamostragem.",
                    className="tool-description",
                ),
                dcc.Upload(
                    id="raster-reproject-upload",
                    children=upload_prompt(
                        "Raster de entrada", "GeoTIFF, JPEG 2000 ou VRT"
                    ),
                    accept=".tif,.tiff,.jp2,.vrt",
                    multiple=False,
                    className="tool-upload",
                ),
                html.Div(
                    [
                        dcc.Input(
                            id="raster-target-srs",
                            value="EPSG:3763",
                            placeholder="CRS de destino",
                            className="tool-input",
                        ),
                        dcc.Input(
                            id="raster-target-resolution",
                            type="number",
                            min=0,
                            placeholder="Resolução opcional",
                            className="tool-input",
                        ),
                    ],
                    className="tool-grid",
                ),
                dcc.Dropdown(
                    id="raster-resampling",
                    options=[
                        {"label": "Vizinho mais próximo", "value": "near"},
                        {"label": "Bilinear", "value": "bilinear"},
                        {"label": "Cúbica", "value": "cubic"},
                        {"label": "Lanczos", "value": "lanczos"},
                        {"label": "Média", "value": "average"},
                        {"label": "Moda", "value": "mode"},
                    ],
                    value="bilinear",
                    clearable=False,
                ),
                html.Button(
                    "Reprojetar e descarregar GeoTIFF",
                    id="run-raster-reproject",
                    className="tool-button",
                ),
                html.Div(id="raster-reproject-status", className="status"),
                dcc.Download(id="raster-reproject-download"),
            ],
            className="tool-body",
        ),
    )


def vector_tools_tab():
    return dcc.Tab(
        label="Vetor",
        value="vector",
        children=html.Section(
            [
                html.Div(
                    [
                        html.P("PROCESSAMENTO VETORIAL", className="eyebrow"),
                        html.H2("Ferramentas Vetor"),
                        html.P(
                            "Cada operação possui entrada própria e formato "
                            "de saída configurável.",
                            className="catalog-intro",
                        ),
                    ],
                    className="catalog-heading",
                ),
                dcc.Tabs(
                    value="vector-convert",
                    className="subtabs",
                    children=[
                vector_convert_tab(),
                dcc.Tab(
                    label="Filtro por atributos",
                    value="vector-filter",
                    children=html.Div(
                        [
                            html.P(
                                "Equivalente ao ogr2ogr -where. "
                                "Aceita GPKG, GeoJSON e Shapefile.",
                                className="tool-description",
                            ),
                            dcc.Upload(
                                id="vector-tool-upload",
                                children=html.Div(
                                    [
                                        html.Strong("Dataset vetorial"),
                                        html.Span(" — selecionar arquivos"),
                                    ]
                                ),
                                accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip",
                                multiple=True,
                                className="tool-upload",
                            ),
                            html.Div(
                                [
                                    dcc.Input(
                                        id="vector-where",
                                        placeholder="Ex.: city = 'Lisboa'",
                                        className="tool-input",
                                    ),
                                    dcc.Dropdown(
                                        id="vector-output-format",
                                        options=VECTOR_FORMAT_OPTIONS,
                                        value="GPKG",
                                        clearable=False,
                                    ),
                                ],
                                className="tool-grid",
                            ),
                            html.Button(
                                "Aplicar filtro e descarregar",
                                id="run-vector-filter",
                                className="tool-button",
                            ),
                            html.Div(id="vector-tool-status", className="status"),
                            dcc.Download(id="vector-tool-download"),
                        ],
                        className="tool-body",
                    ),
                ),
                        vector_reproject_tab(),
                        vector_clip_tab(),
                    ],
                ),
            ],
            className="panel workbench standalone-workbench",
        ),
    )


def raster_tools_tab():
    return dcc.Tab(
        label="Raster",
        value="raster",
        children=html.Section(
            [
                html.Div(
                    [
                        html.P("PROCESSAMENTO RASTER", className="eyebrow"),
                        html.H2("Ferramentas Raster"),
                        html.P(
                            "Conversão, recorte, composição, mosaico, álgebra "
                            "e reprojeção em fluxos separados.",
                            className="catalog-intro",
                        ),
                    ],
                    className="catalog-heading",
                ),
                dcc.Tabs(
                    value="raster-convert",
                    className="subtabs",
                    children=[
                raster_convert_tab(),
                dcc.Tab(
                    label="Recorte por máscara",
                    value="raster-clip",
                    children=html.Div(
                        [
                            html.P(
                                "Recorta um raster pela geometria de "
                                "um Shapefile, GPKG ou GeoJSON.",
                                className="tool-description",
                            ),
                            html.Div(
                                [
                                    dcc.Upload(
                                        id="clip-raster-upload",
                                        children=html.Div(
                                            [
                                                html.Strong("Raster"),
                                                html.Span(" — GeoTIFF, JP2 ou VRT"),
                                            ]
                                        ),
                                        accept=".tif,.tiff,.jp2,.vrt",
                                        multiple=False,
                                        className="tool-upload",
                                    ),
                                    dcc.Upload(
                                        id="clip-mask-upload",
                                        children=html.Div(
                                            [
                                                html.Strong("Máscara vetorial"),
                                                html.Span(
                                                    " — GPKG, GeoJSON ou Shapefile"
                                                ),
                                            ]
                                        ),
                                        accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip",
                                        multiple=True,
                                        className="tool-upload",
                                    ),
                                ],
                                className="tool-grid",
                            ),
                            dcc.Input(
                                id="clip-nodata",
                                type="number",
                                placeholder="NoData de saída (opcional)",
                                className="tool-input",
                            ),
                            html.Button(
                                "Recortar e descarregar GeoTIFF",
                                id="run-raster-clip",
                                className="tool-button",
                            ),
                            html.Div(id="clip-tool-status", className="status"),
                            dcc.Download(id="clip-tool-download"),
                        ],
                        className="tool-body",
                    ),
                ),
                dcc.Tab(
                    label="Composição espectral",
                    value="spectral-composite",
                    children=html.Div(
                        [
                            html.P(
                                "Selecione as bandas individuais. Os nomes dos "
                                "arquivos são usados para identificar B02, B03, "
                                "B04, B05 e B08.",
                                className="tool-description",
                            ),
                            dcc.Upload(
                                id="bands-upload",
                                children=html.Div(
                                    [
                                        html.Strong("Bandas espectrais"),
                                        html.Span(" — selecione 3 ou mais arquivos"),
                                    ]
                                ),
                                accept=".tif,.tiff,.jp2,.vrt",
                                multiple=True,
                                className="tool-upload",
                            ),
                            dcc.Dropdown(
                                id="band-preset",
                                options=[
                                    {"label": config["label"], "value": key}
                                    for key, config in BAND_PRESETS.items()
                                ],
                                value="sentinel_true",
                                clearable=False,
                            ),
                            html.Button(
                                "Combinar e descarregar GeoTIFF",
                                id="run-band-composite",
                                className="tool-button",
                            ),
                            html.Div(id="bands-tool-status", className="status"),
                            dcc.Download(id="bands-tool-download"),
                        ],
                        className="tool-body",
                    ),
                ),
                        raster_mosaic_tab(),
                        raster_calculate_tab(),
                        raster_reproject_tab(),
                    ],
                ),
            ],
            className="panel workbench standalone-workbench",
        ),
    )


app = dash.Dash(__name__, title="GDAL Studio")
server = app.server

install_notice = (
    html.Div(
        [
            html.Strong("Bindings GDAL não encontrados. "),
            html.Span(
                "No Windows com Python 3.11, instale as dependências com "
                "`python -m pip install -r requirements-windows-py311.txt`."
            ),
        ],
        className="notice warning",
    )
    if not GDAL_AVAILABLE
    else html.Div("GDAL pronto para processar dados.", className="notice success")
)

app.layout = html.Div(
    [
        html.Header(
            [
                html.Div(
                    [
                        html.P("PYTHON + DASH", className="eyebrow"),
                        html.H1("GDAL Studio"),
                        html.P(
                            "Inspecione rasters e vetores sem sair do navegador.",
                            className="subtitle",
                        ),
                    ]
                ),
            ],
            className="hero",
        ),
        html.Main(
            [
                install_notice,
                html.Section(
                    [
                        dcc.Upload(
                            id="dataset-upload",
                            children=html.Div(
                                [
                                    html.Strong("Arraste um arquivo aqui"),
                                    html.Span(" ou clique para selecionar"),
                                    html.Small(
                                        "GeoTIFF, VRT, GeoJSON, GeoPackage ou "
                                        "Shapefile completo/ZIP ou CSV com longitude/latitude "
                                        "(máx. 100 MB por arquivo)"
                                    ),
                                ]
                            ),
                            accept=(
                                ".tif,.tiff,.vrt,.csv,.geojson,.json,.gpkg,.fgb,.gml,.kml,.shp,"
                                ".dbf,.shx,.prj,.cpg,.qix,.zip"
                            ),
                            max_size=MAX_UPLOAD_BYTES,
                            multiple=True,
                            className="upload",
                            className_active="upload active",
                            className_reject="upload rejected",
                        ),
                        html.Div(id="upload-status", className="status"),
                    ],
                    className="panel upload-panel",
                ),
                html.Section(
                    [
                        html.Div(
                            [
                                html.P("CAMADA OPCIONAL", className="eyebrow"),
                                html.H2("Polígonos dos endereços"),
                                html.P(
                                    "Adicione lotes, edifícios ou áreas associadas "
                                    "aos pontos de endereço. Se não enviar esta "
                                    "camada, os edifícios serão consultados "
                                    "automaticamente no OpenStreetMap.",
                                    className="catalog-intro",
                                ),
                            ],
                            className="section-heading",
                        ),
                        dcc.Upload(
                            id="polygon-upload",
                            children=html.Div(
                                [
                                    html.Strong("Arraste os polígonos aqui"),
                                    html.Span(" ou clique para selecionar"),
                                    html.Small(
                                        "GPKG, GeoJSON ou Shapefile completo/ZIP"
                                    ),
                                ]
                            ),
                            accept=".geojson,.json,.gpkg,.shp,.dbf,.shx,.prj,.cpg,.qix,.zip",
                            max_size=MAX_UPLOAD_BYTES,
                            multiple=True,
                            className="upload compact",
                            className_active="upload compact active",
                            className_reject="upload compact rejected",
                        ),
                        html.Div(id="polygon-status", className="status"),
                    ],
                    className="panel polygon-upload-panel",
                ),
                html.Section(id="summary", className="metrics"),
                html.Section(
                    [
                        html.Div(
                            [
                                html.Div(
                                    [
                                        html.P("VISUALIZAÇÃO", className="eyebrow"),
                                        html.H2("Pré-visualização"),
                                    ],
                                    className="section-heading",
                                ),
                                html.Div(
                                    [
                                        html.Div(
                                            "Clique num objeto espacial para "
                                            "abrir ferramentas de verificação.",
                                            id="map-selection-label",
                                            className="map-selection-label",
                                        ),
                                        html.Div(
                                            [
                                                html.A(
                                                    "Google Street View",
                                                    id="google-maps-link",
                                                    href="",
                                                    target="_blank",
                                                    rel="noopener noreferrer",
                                                    className="map-action google",
                                                ),
                                                html.A(
                                                    "Apple Maps",
                                                    id="apple-maps-link",
                                                    href="",
                                                    target="_blank",
                                                    rel="noopener noreferrer",
                                                    className="map-action apple",
                                                ),
                                            ],
                                            id="map-actions",
                                            className="map-actions",
                                        ),
                                    ],
                                    className="map-verification",
                                ),
                                dcc.Tabs(
                                    id="preview-tabs",
                                    value="overview",
                                    className="preview-tabs",
                                    children=[
                                        analytical_map_tab(
                                            "Visão geral",
                                            "overview",
                                            "dataset-figure",
                                            "overview-layers",
                                            "overview-tab",
                                            "download-overview-button",
                                        ),
                                        analytical_map_tab(
                                            "Interseções",
                                            "intersections",
                                            "intersection-figure",
                                            "intersection-layers",
                                            "intersection-tab",
                                            "download-intersections-button",
                                        ),
                                        analytical_map_tab(
                                            "Pontos sem interseção",
                                            "unmatched-points",
                                            "unmatched-points-figure",
                                            "unmatched-points-layers",
                                            "unmatched-points-tab",
                                            "download-unmatched-points-button",
                                        ),
                                        analytical_map_tab(
                                            "Polígonos sem pontos",
                                            "unmatched-polygons",
                                            "unmatched-polygons-figure",
                                            "unmatched-polygons-layers",
                                            "unmatched-polygons-tab",
                                            "download-unmatched-polygons-button",
                                        ),
                                    ],
                                ),
                                html.Div(
                                    id="analysis-summary",
                                    className="analysis-summary",
                                ),
                            ],
                            className="panel visualization",
                        ),
                        html.Div(
                            [
                                html.Div(
                                    [
                                        html.P("ATRIBUTOS", className="eyebrow"),
                                        html.H2("Amostra dos dados"),
                                    ],
                                    className="section-heading",
                                ),
                                dash_table.DataTable(
                                    id="attribute-table",
                                    page_size=10,
                                    style_table={"overflowX": "auto"},
                                    style_cell={
                                        "fontFamily": "inherit",
                                        "fontSize": 13,
                                        "padding": "10px",
                                        "textAlign": "left",
                                        "maxWidth": 220,
                                        "overflow": "hidden",
                                        "textOverflow": "ellipsis",
                                    },
                                    style_header={
                                        "backgroundColor": "#edf3ef",
                                        "fontWeight": 700,
                                        "border": "none",
                                    },
                                    style_data={"border": "none"},
                                ),
                            ],
                            className="panel attributes",
                        ),
                    ],
                    className="workspace-grid",
                ),
                html.Details(
                    [
                        html.Summary("Metadados GDAL completos"),
                        html.Pre(id="raw-metadata"),
                    ],
                    className="panel metadata",
                ),
                html.Section(
                    [
                        html.Div(
                            [
                                html.P("FERRAMENTAS", className="eyebrow"),
                                html.H2("Workbench GDAL"),
                                html.P(
                                    "Execute operações vetoriais, raster e espectrais "
                                    "e descarregue os resultados.",
                                    className="catalog-intro",
                                ),
                            ],
                            className="catalog-heading",
                        ),
                        dcc.Tabs(
                            id="operation-tabs",
                            value="vector",
                            className="category-tabs",
                            children=[vector_tools_tab(), raster_tools_tab()] if True else [
                                dcc.Tab(
                                    label="Filtro vetorial",
            value="vector-convert",
                                    children=html.Div(
                                        [
                                            html.P(
                                                "Equivalente ao ogr2ogr -where. "
                                                "Aceita GPKG, GeoJSON e Shapefile.",
                                                className="tool-description",
                                            ),
                                            dcc.Upload(
                                                id="vector-tool-upload",
                                                children=html.Div(
                                                    [
                                                        html.Strong("Dataset vetorial"),
                                                        html.Span(" — selecionar arquivos"),
                                                    ]
                                                ),
                                                accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip",
                                                multiple=True,
                                                className="tool-upload",
                                            ),
                                            html.Div(
                                                [
                                                    dcc.Input(
                                                        id="vector-where",
                                                        placeholder="Ex.: city = 'Lisboa'",
                                                        className="tool-input",
                                                    ),
                                                    dcc.Dropdown(
                                                        id="vector-output-format",
                                                        options=["GPKG", "GeoJSON"],
                                                        value="GPKG",
                                                        clearable=False,
                                                    ),
                                                ],
                                                className="tool-grid",
                                            ),
                                            html.Button(
                                                "Aplicar filtro e descarregar",
                                                id="run-vector-filter",
                                                className="tool-button",
                                            ),
                                            html.Div(id="vector-tool-status", className="status"),
                                            dcc.Download(id="vector-tool-download"),
                                        ],
                                        className="tool-body",
                                    ),
                                ),
                                dcc.Tab(
                                    label="Recorte raster",
            value="raster-convert",
                                    children=html.Div(
                                        [
                                            html.P(
                                                "Recorta um raster pela geometria de "
                                                "um Shapefile, GPKG ou GeoJSON.",
                                                className="tool-description",
                                            ),
                                            html.Div(
                                                [
                                                    dcc.Upload(
                                                        id="clip-raster-upload",
                                                        children=html.Div(
                                                            [
                                                                html.Strong("Raster"),
                                                                html.Span(" — GeoTIFF, JP2 ou VRT"),
                                                            ]
                                                        ),
                                                        accept=".tif,.tiff,.jp2,.vrt",
                                                        multiple=False,
                                                        className="tool-upload",
                                                    ),
                                                    dcc.Upload(
                                                        id="clip-mask-upload",
                                                        children=html.Div(
                                                            [
                                                                html.Strong("Máscara vetorial"),
                                                                html.Span(" — GPKG, GeoJSON ou Shapefile"),
                                                            ]
                                                        ),
                                                        accept=".gpkg,.geojson,.json,.shp,.dbf,.shx,.prj,.cpg,.zip",
                                                        multiple=True,
                                                        className="tool-upload",
                                                    ),
                                                ],
                                                className="tool-grid",
                                            ),
                                            dcc.Input(
                                                id="clip-nodata",
                                                type="number",
                                                placeholder="NoData de saída (opcional)",
                                                className="tool-input",
                                            ),
                                            html.Button(
                                                "Recortar e descarregar GeoTIFF",
                                                id="run-raster-clip",
                                                className="tool-button",
                                            ),
                                            html.Div(id="clip-tool-status", className="status"),
                                            dcc.Download(id="clip-tool-download"),
                                        ],
                                        className="tool-body",
                                    ),
                                ),
                                dcc.Tab(
                                    label="Composição espectral",
                                    value="spectral-composite",
                                    children=html.Div(
                                        [
                                            html.P(
                                                "Selecione as bandas individuais. "
                                                "Os nomes dos arquivos são usados para "
                                                "identificar B02, B03, B04, B05 e B08.",
                                                className="tool-description",
                                            ),
                                            dcc.Upload(
                                                id="bands-upload",
                                                children=html.Div(
                                                    [
                                                        html.Strong("Bandas espectrais"),
                                                        html.Span(" — selecione 3 ou mais arquivos"),
                                                    ]
                                                ),
                                                accept=".tif,.tiff,.jp2,.vrt",
                                                multiple=True,
                                                className="tool-upload",
                                            ),
                                            dcc.Dropdown(
                                                id="band-preset",
                                                options=[
                                                    {
                                                        "label": config["label"],
                                                        "value": key,
                                                    }
                                                    for key, config in BAND_PRESETS.items()
                                                ],
                                                value="sentinel_true",
                                                clearable=False,
                                            ),
                                            html.Button(
                                                "Combinar e descarregar GeoTIFF",
                                                id="run-band-composite",
                                                className="tool-button",
                                            ),
                                            html.Div(id="bands-tool-status", className="status"),
                                            dcc.Download(id="bands-tool-download"),
                                        ],
                                        className="tool-body",
                                    ),
                                ),
                            ],
                        ),
                    ],
                    className="panel workbench",
                ),
                html.Section(
                    [
                        html.Div(
                            [
                                html.P("WORKBENCH", className="eyebrow"),
                                html.H2("Catálogo de operações GDAL / OGR"),
                                html.P(
                                    "Explore as funções que podem virar ferramentas "
                                    "da aplicação. As utilities executam workflows "
                                    "completos; Dataset, Layer e Geometry dão controlo "
                                    "mais fino.",
                                    className="catalog-intro",
                                ),
                            ],
                            className="catalog-heading",
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="catalog-category",
                                    options=["Todas", *catalog_categories()],
                                    value="Todas",
                                    clearable=False,
                                    className="catalog-control",
                                ),
                                dcc.Input(
                                    id="catalog-search",
                                    type="search",
                                    placeholder="Pesquisar função ou uso...",
                                    debounce=False,
                                    className="catalog-search",
                                ),
                            ],
                            className="catalog-filters",
                        ),
                        dash_table.DataTable(
                            id="api-catalog",
                            columns=[
                                {"name": "Módulo", "id": "module"},
                                {"name": "Categoria", "id": "category"},
                                {"name": "Função", "id": "function"},
                                {"name": "O que faz", "id": "purpose"},
                                {"name": "Uso na aplicação", "id": "app_use"},
                            ],
                            data=filter_catalog("Todas", None),
                            page_size=10,
                            sort_action="native",
                            filter_action="none",
                            style_table={"overflowX": "auto"},
                            style_cell={
                                "fontFamily": "inherit",
                                "fontSize": 13,
                                "padding": "11px",
                                "textAlign": "left",
                                "whiteSpace": "normal",
                                "height": "auto",
                            },
                            style_header={
                                "backgroundColor": "#173f35",
                                "color": "white",
                                "fontWeight": 700,
                                "border": "none",
                            },
                            style_data_conditional=[
                                {
                                    "if": {"column_id": "function"},
                                    "fontWeight": 700,
                                    "color": "#1f6f5c",
                                }
                            ],
                        ),
                    ],
                    className="panel catalog",
                ),
            ]
        ),
        html.Footer(
            "Protótipo local. Os uploads são processados em diretórios temporários."
        ),
    ],
    className="app-shell",
)

legacy_layout = app.layout
legacy_main_children = legacy_layout.children[1].children
visualization_panel = legacy_main_children[4].children[0]
attributes_panel = legacy_main_children[4].children[1]
viewer_children = [
    legacy_main_children[0],
    legacy_main_children[1],
    legacy_main_children[3],
    visualization_panel,
    legacy_main_children[5],
    attributes_panel,
]
catalog_panel = legacy_main_children[7]

app.layout = html.Div(
    [
        dcc.Store(id="analysis-download-data", storage_type="memory"),
        dcc.Download(id="download-overview"),
        dcc.Download(id="download-intersections"),
        dcc.Download(id="download-unmatched-points"),
        dcc.Download(id="download-unmatched-polygons"),
        legacy_layout.children[0],
        dcc.Tabs(
            id="main-navigation",
            value="viewer",
            className="main-navigation",
            children=[
                dcc.Tab(
                    label="Visualização",
                    value="viewer",
                    children=html.Main(viewer_children),
                ),
                vector_tools_tab(),
                raster_tools_tab(),
                dcc.Tab(
                    label="Catálogo GDAL",
                    value="catalog",
                    children=html.Main([catalog_panel]),
                ),
            ],
        ),
        legacy_layout.children[2],
    ],
    className="app-shell",
)


@callback(
    Output("upload-status", "children"),
    Output("upload-status", "className"),
    Output("summary", "children"),
    Output("dataset-figure", "figure"),
    Output("intersection-figure", "figure"),
    Output("unmatched-points-figure", "figure"),
    Output("unmatched-polygons-figure", "figure"),
    Output("attribute-table", "data"),
    Output("attribute-table", "columns"),
    Output("raw-metadata", "children"),
    Output("analysis-summary", "children"),
    Output("overview-tab", "label"),
    Output("intersection-tab", "label"),
    Output("unmatched-points-tab", "label"),
    Output("unmatched-polygons-tab", "label"),
    Output("analysis-download-data", "data"),
    Input("dataset-upload", "contents"),
    State("dataset-upload", "filename"),
    prevent_initial_call=True,
)
def process_dataset(
    contents: list[str] | str | None,
    filename: list[str] | str | None,
):
    if not contents or not filename:
        return (
            "Nenhum arquivo recebido.",
            "status error",
            [],
            empty_figure(),
            empty_figure(),
            empty_figure(),
            empty_figure(),
            [],
            [],
            "",
            [],
            "Visão geral",
            "Interseções",
            "Pontos sem interseção",
            "Polígonos sem pontos",
            None,
        )

    try:
        result = inspect_uploads_with_osm(contents, filename)
        display_name = ", ".join(filename) if isinstance(filename, list) else filename
        columns = [{"name": name, "id": name} for name in result.table_columns]
        counts = result.metadata.get("spatialAnalysis", {})
        total = counts.get("addressCount", 0)
        buildings = counts.get("buildingCount", 0)
        matched = counts.get("matchedAddressCount", 0)
        matched_buildings = counts.get("matchedBuildingCount", 0)
        unmatched = counts.get("unmatchedAddressCount", 0)
        empty_buildings = counts.get("unmatchedBuildingCount", 0)
        figures = result.map_figures or {
            "overview": result.figure,
        }
        return (
            f"{display_name} processado com sucesso.",
            "status success-text",
            summary_cards(result),
            figures["overview"],
            figures.get(
                "intersections",
                empty_figure("Abra esta aba para carregar as interseções"),
            ),
            figures.get(
                "unmatched_points",
                empty_figure("Abra esta aba para carregar os pontos"),
            ),
            figures.get(
                "unmatched_polygons",
                empty_figure("Abra esta aba para carregar os polígonos"),
            ),
            result.table_rows,
            columns,
            json.dumps(result.metadata, ensure_ascii=False, indent=2, default=str),
            [
                metric("Endereços", str(total)),
                metric("Polígonos", str(buildings)),
                metric("Com polígono", str(matched)),
                metric("Polígonos ocupados", str(matched_buildings)),
                metric("Sem polígono", str(unmatched)),
                metric("Polígonos sem endereço", str(empty_buildings)),
            ],
            f"Visão geral ({total})",
            f"Interseções ({matched})",
            f"Pontos sem interseção ({unmatched})",
            f"Polígonos sem pontos ({empty_buildings})",
            cache_analysis_downloads(result.download_layers),
        )
    except Exception as exc:
        display_name = ", ".join(filename) if isinstance(filename, list) else filename
        return (
            f"Não foi possível processar {display_name}: {exc}",
            "status error",
            [],
            empty_figure("Falha ao abrir o dataset"),
            empty_figure("Falha ao abrir o dataset"),
            empty_figure("Falha ao abrir o dataset"),
            empty_figure("Falha ao abrir o dataset"),
            [],
            [],
            "",
            [],
            "Visão geral",
            "Interseções",
            "Pontos sem interseção",
            "Polígonos sem pontos",
            None,
        )


@callback(
    Output("api-catalog", "data"),
    Input("catalog-category", "value"),
    Input("catalog-search", "value"),
)
def update_catalog(category: str | None, search: str | None):
    return filter_catalog(category, search)


def layer_callback(graph_id: str, control_id: str):
    @callback(
        Output(graph_id, "figure", allow_duplicate=True),
        Input(control_id, "value"),
        State(graph_id, "figure"),
        prevent_initial_call=True,
    )
    def update_layers(visible_layers, figure):
        if not figure:
            return no_update
        return set_map_layers(figure, visible_layers)

    return update_layers


layer_callback("dataset-figure", "overview-layers")
layer_callback("intersection-figure", "intersection-layers")
layer_callback("unmatched-points-figure", "unmatched-points-layers")
layer_callback("unmatched-polygons-figure", "unmatched-polygons-layers")


@callback(
    Output("intersection-figure", "figure", allow_duplicate=True),
    Output("unmatched-points-figure", "figure", allow_duplicate=True),
    Output("unmatched-polygons-figure", "figure", allow_duplicate=True),
    Input("preview-tabs", "value"),
    State("analysis-download-data", "data"),
    State("intersection-figure", "figure"),
    State("unmatched-points-figure", "figure"),
    State("unmatched-polygons-figure", "figure"),
    prevent_initial_call=True,
)
def load_analysis_tab(
    active_tab,
    download_token,
    intersection_figure,
    unmatched_points_figure,
    unmatched_polygons_figure,
):
    download_data = get_cached_analysis_downloads(download_token)
    if not download_data:
        return no_update, no_update, no_update

    configurations = {
        "intersections": (
            "intersections",
            intersection_figure,
            0,
        ),
        "unmatched-points": (
            "unmatched_points",
            unmatched_points_figure,
            1,
        ),
        "unmatched-polygons": (
            "unmatched_polygons",
            unmatched_polygons_figure,
            2,
        ),
    }
    configuration = configurations.get(active_tab)
    if configuration is None:
        return no_update, no_update, no_update
    result_key, current_figure, output_index = configuration
    if current_figure and current_figure.get("data"):
        return no_update, no_update, no_update

    groups = download_data.get(result_key, {})
    figure = combined_vector_figure(
        groups.get("addresses", []),
        groups.get("buildings", []),
    )
    outputs = [no_update, no_update, no_update]
    outputs[output_index] = figure
    return tuple(outputs)


@callback(
    Output("download-overview-button", "disabled"),
    Output("download-intersections-button", "disabled"),
    Output("download-unmatched-points-button", "disabled"),
    Output("download-unmatched-polygons-button", "disabled"),
    Input("analysis-download-data", "data"),
)
def enable_analysis_downloads(download_token):
    disabled = not bool(download_token)
    return disabled, disabled, disabled, disabled


def analysis_download_callback(
    button_id: str,
    download_id: str,
    result_key: str,
    filename: str,
):
    @callback(
        Output(download_id, "data"),
        Input(button_id, "n_clicks"),
        State("analysis-download-data", "data"),
        prevent_initial_call=True,
    )
    def download_analysis(n_clicks, download_token):
        download_data = get_cached_analysis_downloads(download_token)
        if not n_clicks or not download_data or result_key not in download_data:
            return no_update
        content = export_feature_groups_gpkg(download_data[result_key])
        return dcc.send_bytes(content, filename)

    return download_analysis


analysis_download_callback(
    "download-overview-button",
    "download-overview",
    "overview",
    "visao_geral.gpkg",
)
analysis_download_callback(
    "download-intersections-button",
    "download-intersections",
    "intersections",
    "intersecoes.gpkg",
)
analysis_download_callback(
    "download-unmatched-points-button",
    "download-unmatched-points",
    "unmatched_points",
    "enderecos_sem_poligono.gpkg",
)
analysis_download_callback(
    "download-unmatched-polygons-button",
    "download-unmatched-polygons",
    "unmatched_polygons",
    "poligonos_sem_endereco.gpkg",
)


def verification_links(click_data: dict | None, figure: dict | None = None):
    if not click_data or not click_data.get("points"):
        return None
    point = click_data["points"][0]
    customdata = point.get("customdata")

    try:
        if customdata and customdata[0] == "address":
            latitude = float(customdata[1])
            longitude = float(customdata[2])
        elif point.get("lat") is not None and point.get("lon") is not None:
            latitude = float(point["lat"])
            longitude = float(point["lon"])
        elif figure is not None:
            curve_number = int(point["curveNumber"])
            point_number = int(point["pointNumber"])
            trace = figure["data"][curve_number]
            trace_customdata = trace.get("customdata") or []
            if (
                point_number < len(trace_customdata)
                and trace_customdata[point_number][0] == "address"
            ):
                latitude = float(trace_customdata[point_number][1])
                longitude = float(trace_customdata[point_number][2])
            elif trace.get("type") == "scattermap":
                latitude = float(trace["lat"][point_number])
                longitude = float(trace["lon"][point_number])
            else:
                return None
        else:
            return None
    except (TypeError, ValueError, IndexError, KeyError):
        return None

    google = (
        "https://www.google.com/maps/@?api=1&map_action=pano"
        f"&viewpoint={latitude:.7f},{longitude:.7f}"
    )
    apple = (
        "https://maps.apple.com/place?"
        f"coordinate={latitude:.7f},{longitude:.7f}"
    )
    return latitude, longitude, google, apple


@callback(
    Output("google-maps-link", "href"),
    Output("apple-maps-link", "href"),
    Output("map-selection-label", "children"),
    Input("dataset-figure", "clickData"),
    Input("intersection-figure", "clickData"),
    Input("unmatched-points-figure", "clickData"),
    Input("unmatched-polygons-figure", "clickData"),
    State("dataset-figure", "figure"),
    State("intersection-figure", "figure"),
    State("unmatched-points-figure", "figure"),
    State("unmatched-polygons-figure", "figure"),
)
def select_map_point(
    overview_click,
    intersection_click=None,
    unmatched_points_click=None,
    unmatched_polygons_click=None,
    overview_figure=None,
    intersection_figure=None,
    unmatched_points_figure=None,
    unmatched_polygons_figure=None,
):
    click_by_graph = {
        "dataset-figure": (overview_click, overview_figure),
        "intersection-figure": (intersection_click, intersection_figure),
        "unmatched-points-figure": (
            unmatched_points_click,
            unmatched_points_figure,
        ),
        "unmatched-polygons-figure": (
            unmatched_polygons_click,
            unmatched_polygons_figure,
        ),
    }
    try:
        triggered_id = ctx.triggered_id
    except MissingCallbackContextException:
        triggered_id = None
    if triggered_id is None:
        triggered_id = next(
            (
                graph_id
                for graph_id, (click_data, _) in click_by_graph.items()
                if click_data
            ),
            "dataset-figure",
        )
    click_data, figure = click_by_graph.get(
        triggered_id, (overview_click, overview_figure)
    )
    links = verification_links(click_data, figure)
    if links is None:
        return no_update, no_update, no_update

    latitude, longitude, google, apple = links
    return (
        google,
        apple,
        f"Ponto selecionado: {latitude:.7f}, {longitude:.7f}",
    )


@callback(
    Output("vector-convert-download", "data"),
    Output("vector-convert-status", "children"),
    Input("run-vector-convert", "n_clicks"),
    State("vector-convert-upload", "contents"),
    State("vector-convert-upload", "filename"),
    State("vector-convert-format", "value"),
    prevent_initial_call=True,
)
def run_vector_convert(n_clicks, contents, filenames, output_format):
    if not n_clicks:
        return no_update, no_update
    try:
        result = vector_convert(contents, filenames, output_format)
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("vector-tool-download", "data"),
    Output("vector-tool-status", "children"),
    Input("run-vector-filter", "n_clicks"),
    State("vector-tool-upload", "contents"),
    State("vector-tool-upload", "filename"),
    State("vector-where", "value"),
    State("vector-output-format", "value"),
    prevent_initial_call=True,
)
def run_vector_filter(n_clicks, contents, filenames, where, output_format):
    if not n_clicks:
        return no_update, no_update
    try:
        result = vector_filter(contents, filenames, where, output_format)
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("vector-reproject-download", "data"),
    Output("vector-reproject-status", "children"),
    Input("run-vector-reproject", "n_clicks"),
    State("vector-reproject-upload", "contents"),
    State("vector-reproject-upload", "filename"),
    State("vector-target-srs", "value"),
    State("vector-reproject-format", "value"),
    prevent_initial_call=True,
)
def run_vector_reproject(n_clicks, contents, filenames, target_srs, output_format):
    if not n_clicks:
        return no_update, no_update
    try:
        result = vector_reproject(contents, filenames, target_srs, output_format)
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("vector-clip-download", "data"),
    Output("vector-clip-status", "children"),
    Input("run-vector-clip", "n_clicks"),
    State("vector-clip-upload", "contents"),
    State("vector-clip-upload", "filename"),
    State("vector-clip-mask-upload", "contents"),
    State("vector-clip-mask-upload", "filename"),
    State("vector-clip-format", "value"),
    prevent_initial_call=True,
)
def run_vector_clip(
    n_clicks,
    vector_contents,
    vector_filenames,
    mask_contents,
    mask_filenames,
    output_format,
):
    if not n_clicks:
        return no_update, no_update
    try:
        result = vector_clip(
            vector_contents,
            vector_filenames,
            mask_contents,
            mask_filenames,
            output_format,
        )
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("raster-convert-download", "data"),
    Output("raster-convert-status", "children"),
    Input("run-raster-convert", "n_clicks"),
    State("raster-convert-upload", "contents"),
    State("raster-convert-upload", "filename"),
    State("raster-convert-format", "value"),
    prevent_initial_call=True,
)
def run_raster_convert(n_clicks, contents, filenames, output_format):
    if not n_clicks:
        return no_update, no_update
    try:
        result = raster_convert(contents, filenames, output_format)
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("clip-tool-download", "data"),
    Output("clip-tool-status", "children"),
    Input("run-raster-clip", "n_clicks"),
    State("clip-raster-upload", "contents"),
    State("clip-raster-upload", "filename"),
    State("clip-mask-upload", "contents"),
    State("clip-mask-upload", "filename"),
    State("clip-nodata", "value"),
    prevent_initial_call=True,
)
def run_raster_clip(
    n_clicks,
    raster_contents,
    raster_filenames,
    mask_contents,
    mask_filenames,
    nodata,
):
    if not n_clicks:
        return no_update, no_update
    try:
        result = raster_clip(
            raster_contents,
            raster_filenames,
            mask_contents,
            mask_filenames,
            nodata,
        )
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("raster-reproject-download", "data"),
    Output("raster-reproject-status", "children"),
    Input("run-raster-reproject", "n_clicks"),
    State("raster-reproject-upload", "contents"),
    State("raster-reproject-upload", "filename"),
    State("raster-target-srs", "value"),
    State("raster-target-resolution", "value"),
    State("raster-resampling", "value"),
    prevent_initial_call=True,
)
def run_raster_reproject(
    n_clicks,
    contents,
    filenames,
    target_srs,
    resolution,
    resampling,
):
    if not n_clicks:
        return no_update, no_update
    try:
        result = raster_reproject(
            contents,
            filenames,
            target_srs,
            resolution,
            resampling,
        )
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("raster-mosaic-download", "data"),
    Output("raster-mosaic-status", "children"),
    Input("run-raster-mosaic", "n_clicks"),
    State("raster-mosaic-upload", "contents"),
    State("raster-mosaic-upload", "filename"),
    State("raster-mosaic-format", "value"),
    State("raster-mosaic-resampling", "value"),
    prevent_initial_call=True,
)
def run_raster_mosaic(
    n_clicks,
    contents,
    filenames,
    output_format,
    resampling,
):
    if not n_clicks:
        return no_update, no_update
    try:
        result = raster_mosaic(
            contents,
            filenames,
            output_format,
            resampling,
        )
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("raster-calculate-download", "data"),
    Output("raster-calculate-status", "children"),
    Input("run-raster-calculate", "n_clicks"),
    State("raster-calc-a-upload", "contents"),
    State("raster-calc-a-upload", "filename"),
    State("raster-calc-b-upload", "contents"),
    State("raster-calc-b-upload", "filename"),
    State("raster-calculation", "value"),
    prevent_initial_call=True,
)
def run_raster_calculate(
    n_clicks,
    a_contents,
    a_filenames,
    b_contents,
    b_filenames,
    calculation,
):
    if not n_clicks:
        return no_update, no_update
    try:
        result = raster_calculate(
            a_contents,
            a_filenames,
            b_contents,
            b_filenames,
            calculation,
        )
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


@callback(
    Output("bands-tool-download", "data"),
    Output("bands-tool-status", "children"),
    Input("run-band-composite", "n_clicks"),
    State("bands-upload", "contents"),
    State("bands-upload", "filename"),
    State("band-preset", "value"),
    prevent_initial_call=True,
)
def run_band_composite(n_clicks, contents, filenames, preset):
    if not n_clicks:
        return no_update, no_update
    try:
        result = spectral_composite(contents, filenames, preset)
        return dcc.send_bytes(result.content, result.filename), result.message
    except Exception as exc:
        return no_update, f"Erro: {exc}"


if __name__ == "__main__":
    app.run(debug=False)
