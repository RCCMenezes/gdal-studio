from __future__ import annotations

import json
import pkgutil

import gdal_env  # noqa: F401  (antes de usar o GDAL)

try:
    from osgeo import gdal
except ImportError:
    gdal = None

try:
    import osgeo_utils
except ImportError:
    osgeo_utils = None

GDAL_API_CATALOG = [
    {
        "module": "gdal",
        "category": "Entrada e metadados",
        "function": "OpenEx",
        "purpose": "Abre raster ou vetor com flags explícitas de acesso.",
        "app_use": "Upload e detecção automática do tipo de dataset.",
    },
    {
        "module": "gdal",
        "category": "Entrada e metadados",
        "function": "Info",
        "purpose": "Retorna metadados, georreferência e estatísticas raster.",
        "app_use": "Painel de diagnóstico e exportação JSON.",
    },
    {
        "module": "gdal.Dataset",
        "category": "Raster",
        "function": "ReadAsArray",
        "purpose": "Lê bandas raster como arrays NumPy.",
        "app_use": "Preview, histogramas e análises numéricas.",
    },
    {
        "module": "gdal.Band",
        "category": "Raster",
        "function": "GetStatistics",
        "purpose": "Calcula mínimo, máximo, média e desvio padrão.",
        "app_use": "Resumo estatístico por banda.",
    },
    {
        "module": "gdal",
        "category": "Conversão",
        "function": "Translate",
        "purpose": "Converte, recorta e reamostra datasets raster.",
        "app_use": "Exportar GeoTIFF, COG, PNG e subconjuntos.",
    },
    {
        "module": "gdal",
        "category": "Reprojeção",
        "function": "Warp",
        "purpose": "Reprojeta, mosaica e recorta rasters.",
        "app_use": "Transformar CRS e recortar por limites ou máscara.",
    },
    {
        "module": "gdal",
        "category": "Composição",
        "function": "BuildVRT",
        "purpose": "Cria mosaicos virtuais sem copiar pixels.",
        "app_use": "Combinar vários rasters antes de exportar.",
    },
    {
        "module": "gdal",
        "category": "Raster",
        "function": "Rasterize",
        "purpose": "Converte feições vetoriais em pixels.",
        "app_use": "Criar máscaras ou rasters por atributo.",
    },
    {
        "module": "gdal",
        "category": "Vetor",
        "function": "Polygonize",
        "purpose": "Converte regiões raster em polígonos.",
        "app_use": "Extrair classes e manchas de um raster.",
    },
    {
        "module": "gdal",
        "category": "Terreno",
        "function": "DEMProcessing",
        "purpose": "Gera hillshade, declive, aspeto e outros derivados.",
        "app_use": "Ferramentas para modelos digitais de elevação.",
    },
    {
        "module": "gdal",
        "category": "Interpolação",
        "function": "Grid",
        "purpose": "Interpola pontos dispersos para uma grelha raster.",
        "app_use": "Criar superfícies a partir de amostras.",
    },
    {
        "module": "gdal",
        "category": "Terreno",
        "function": "Contour",
        "purpose": "Cria curvas ou polígonos de nível.",
        "app_use": "Derivar isolinhas de um raster de elevação.",
    },
    {
        "module": "gdal",
        "category": "Raster",
        "function": "FillNodata",
        "purpose": "Interpola pequenas regiões sem dados.",
        "app_use": "Corrigir lacunas em superfícies contínuas.",
    },
    {
        "module": "gdal",
        "category": "Raster",
        "function": "SieveFilter",
        "purpose": "Remove regiões raster menores que um limiar.",
        "app_use": "Limpar classificações raster.",
    },
    {
        "module": "gdal",
        "category": "Conversão",
        "function": "VectorTranslate",
        "purpose": "Converte, filtra, recorta e reprojeta vetores.",
        "app_use": "Exportar GeoJSON, GeoPackage e Shapefile.",
    },
    {
        "module": "ogr.Layer",
        "category": "Vetor",
        "function": "SetAttributeFilter",
        "purpose": "Aplica uma expressão SQL aos atributos.",
        "app_use": "Filtros interativos na tabela e no mapa.",
    },
    {
        "module": "ogr.Layer",
        "category": "Vetor",
        "function": "SetSpatialFilter",
        "purpose": "Restringe feições por uma geometria.",
        "app_use": "Selecionar por área desenhada no mapa.",
    },
    {
        "module": "ogr.Layer",
        "category": "Vetor",
        "function": "GetFeatureCount",
        "purpose": "Obtém a quantidade de feições da camada.",
        "app_use": "Métricas e validação de filtros.",
    },
    {
        "module": "ogr.Geometry",
        "category": "Geometria",
        "function": "Buffer",
        "purpose": "Cria uma zona a uma distância da geometria.",
        "app_use": "Análise de proximidade.",
    },
    {
        "module": "ogr.Geometry",
        "category": "Geometria",
        "function": "Intersection",
        "purpose": "Calcula a interseção entre geometrias.",
        "app_use": "Recortes e sobreposição espacial.",
    },
    {
        "module": "ogr.Geometry",
        "category": "Geometria",
        "function": "SimplifyPreserveTopology",
        "purpose": "Reduz vértices preservando a topologia.",
        "app_use": "Previews e exports mais leves.",
    },
    {
        "module": "osr",
        "category": "Reprojeção",
        "function": "CoordinateTransformation",
        "purpose": "Transforma coordenadas entre sistemas de referência.",
        "app_use": "Normalizar previews para WGS84.",
    },
]

IMPLEMENTED_ALGORITHMS = {
    ("Vetor", "convert"): "Disponível na aba Vetor",
    ("Vetor", "filter"): "Disponível na aba Vetor",
    ("Vetor", "clip"): "Disponível na aba Vetor",
    ("Vetor", "reproject"): "Disponível na aba Vetor",
    ("Raster", "clip"): "Disponível na aba Raster",
    ("Raster", "calc"): "Disponível na aba Raster",
    ("Raster", "convert"): "Disponível na aba Raster",
    ("Raster", "mosaic"): "Disponível na aba Raster",
    ("Raster", "reproject"): "Disponível na aba Raster",
    ("Raster", "stack"): "Disponível como composição espectral",
}

PYTHON_UTILITY_INFO = {
    "gdal2tiles": ("Raster", "Gera mosaicos de tiles para mapas web."),
    "gdal2xyz": ("Raster", "Exporta valores de pixels como coordenadas XYZ."),
    "gdal_calc": ("Raster", "Executa álgebra raster com expressões NumPy."),
    "gdal_edit": ("Raster", "Edita metadados e georreferência de um raster."),
    "gdal_fillnodata": ("Raster", "Preenche regiões nodata por interpolação."),
    "gdal_merge": ("Raster", "Combina vários rasters em um mosaico."),
    "gdal_pansharpen": ("Raster", "Combina banda pancromática com bandas multiespectrais."),
    "gdal_polygonize": ("Raster", "Converte regiões raster em polígonos vetoriais."),
    "gdal_proximity": ("Raster", "Calcula distâncias até pixels-alvo."),
    "gdal_retile": ("Raster", "Reorganiza um raster em tiles e pirâmides."),
    "gdal_sieve": ("Raster", "Remove pequenas regiões de um raster classificado."),
    "gdalattachpct": ("Raster", "Anexa uma tabela de cores a um raster."),
    "gdalcompare": ("Raster", "Compara estrutura e pixels de dois rasters."),
    "gdalmove": ("Raster", "Atualiza a georreferência após deslocamento do raster."),
    "pct2rgb": ("Raster", "Converte raster paletizado em RGB."),
    "rgb2pct": ("Raster", "Converte raster RGB para uma paleta de cores."),
    "ogr_layer_algebra": ("Vetor", "Executa álgebra de camadas: clip, union e intersection."),
    "ogrmerge": ("Vetor", "Combina várias fontes ou camadas vetoriais."),
}


def installed_algorithm_catalog() -> list[dict[str, str]]:
    if gdal is None or not hasattr(gdal, "GetGlobalAlgorithmRegistry"):
        return []
    registry = gdal.GetGlobalAlgorithmRegistry()
    rows = []
    for top_name, category in (("vector", "Vetor"), ("raster", "Raster")):
        top = registry.InstantiateAlg(top_name)
        for name in top.GetSubAlgorithmNames():
            algorithm = top.InstantiateSubAlgorithm(name)
            usage = json.loads(algorithm.GetUsageAsJSON())
            rows.append(
                {
                    "module": f"gdal {top_name}",
                    "category": category,
                    "function": name,
                    "purpose": usage.get("description", ""),
                    "app_use": IMPLEMENTED_ALGORITHMS.get(
                        (category, name),
                        "Disponível no GDAL; interface ainda não adicionada",
                    ),
                }
            )
    return rows


def installed_python_utility_catalog() -> list[dict[str, str]]:
    if osgeo_utils is None:
        return []
    installed_names = {
        module.name
        for module in pkgutil.iter_modules(osgeo_utils.__path__)
        if not module.ispkg and not module.name.startswith("_")
    }
    rows = []
    for name in sorted(installed_names):
        category, purpose = PYTHON_UTILITY_INFO.get(
            name,
            ("Raster", "Utilitário Python incluído na instalação do GDAL."),
        )
        rows.append(
            {
                "module": "osgeo_utils",
                "category": category,
                "function": name,
                "purpose": purpose,
                "app_use": "Disponível no Python; interface ainda não adicionada",
            }
        )
    return rows


def full_catalog() -> list[dict[str, str]]:
    installed = installed_algorithm_catalog() + installed_python_utility_catalog()
    return installed or GDAL_API_CATALOG


def catalog_categories() -> list[str]:
    return sorted({item["category"] for item in full_catalog()})


def filter_catalog(category: str | None, search: str | None) -> list[dict[str, str]]:
    term = (search or "").strip().casefold()
    rows = full_catalog()
    if category and category != "Todas":
        rows = [row for row in rows if row["category"] == category]
    if term:
        rows = [
            row
            for row in rows
            if term
            in " ".join(
                (
                    row["module"],
                    row["function"],
                    row["purpose"],
                    row["app_use"],
                )
            ).casefold()
        ]
    return rows
