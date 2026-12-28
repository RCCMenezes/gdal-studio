# GDAL Studio

[English summary](#english-summary)

Página local para carregar, ver e processar dados geográficos com o GDAL (Geospatial Data Abstraction Library), sem sair do navegador. Feita em Python com Dash.

![Pontos de um CSV cruzados com edifícios do OpenStreetMap](docs/screens/01_pontos.png)

## O que faz

- Abre imagens georreferenciadas (rasters) e dados vetoriais, com mapa, tabela de atributos e metadados.
- Cruza pontos com polígonos: mostra os pontos dentro e fora dos polígonos e os polígonos sem pontos. Os edifícios vêm do OpenStreetMap ou, em alternativa, da Overture Maps.
- Vetores: converte, filtra, reprojeta e recorta por máscara.
- Rasters: converte, reprojeta, recorta, junta em mosaico, calcula entre dois rasters e compõe bandas de Sentinel-2 e Landsat.
- Inclui um catálogo pesquisável das funções do GDAL.

| | Formatos |
|---|---|
| Entrada vetorial | GeoJSON, GeoPackage, Shapefile (ZIP ou ficheiros juntos), FlatGeobuf, GML, KML, CSV com longitude e latitude |
| Entrada raster | GeoTIFF e VRT; as ferramentas de raster aceitam também JPEG 2000 |
| Saída vetorial | GeoPackage, GeoJSON, Shapefile, FlatGeobuf, KML, GML, GeoParquet |
| Saída raster | GeoTIFF e COG (Cloud Optimized GeoTIFF) |

![Raster aberto no visualizador](docs/screens/02_raster.png)

## Instalação

### Windows, com Python 3.11

Na pasta do projeto, em PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows-py311.txt
.\.venv\Scripts\python.exe app.py
```

O ficheiro de requisitos descarrega o GDAL já compilado para Python 3.11 de 64 bits.

### Conda

```powershell
conda env create -f environment.yml
conda activate gdal-dash
python app.py
```

Esta instalação ainda não foi testada.

Depois abra http://127.0.0.1:8050. Se a porta estiver ocupada, escolha outra antes de arrancar:

```powershell
$env:PORT = "8060"
```

## Limites

- 100 MB por ficheiro.
- O CSV tem de ter coordenadas em graus (WGS 84), em colunas como `longitude` e `latitude`, `lon` e `lat` ou `x` e `y`.
- A consulta automática de edifícios só é feita em áreas pequenas, até 0,2 graus de lado.
- No cálculo entre rasters, os dois têm de ter as mesmas dimensões, a mesma grelha e o mesmo sistema de coordenadas.

## Privacidade

Os ficheiros são processados no próprio computador. Ao abrir dados vetoriais, a área que ocupam é enviada ao serviço Overpass, do OpenStreetMap, e, se necessário, à Overture Maps, para obter edifícios e ruas.

## Testes

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest
```

## Estrutura

- `app.py`: página e ações.
- `gdal_service.py`: leitura, metadados e mapas.
- `operations_service.py`: conversões, recortes e cálculos.
- `gdal_env.py`: garante que são usados os dados do GDAL instalado, mesmo que outro programa, como o PostgreSQL, tenha definido `PROJ_LIB`.
- `osm_service.py` e `overture_service.py`: edifícios e ruas.
- `api_catalog.py`: catálogo de funções.
- `tests/`: testes automáticos.

Mais pormenores em [DOCUMENTACAO_APLICACAO.md](DOCUMENTACAO_APLICACAO.md).

## Fontes dos dados

Mapas, edifícios e ruas: © colaboradores do [OpenStreetMap](https://www.openstreetmap.org/copyright), licença ODbL. Dados alternativos: [Overture Maps Foundation](https://docs.overturemaps.org/attribution/).

## Licença

Código sob a licença [MIT](LICENSE). Os dados do OpenStreetMap mantêm a licença ODbL.

## English summary

GDAL Studio is a local web page for opening, viewing and processing geographic data with GDAL (Geospatial Data Abstraction Library), without leaving the browser. It is written in Python with Dash. The interface is in Portuguese.

**What it does**

- Opens georeferenced images (rasters) and vector data, with a map, an attribute table and metadata.
- Compares points with polygons: points inside and outside the polygons, and polygons without points. Buildings come from OpenStreetMap or, alternatively, Overture Maps.
- Vectors: convert, filter, reproject and clip by mask.
- Rasters: convert, reproject, clip, mosaic, calculate between two rasters and combine Sentinel-2 and Landsat bands.
- Includes a searchable catalogue of GDAL functions.

**How to run (Windows, Python 3.11)**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows-py311.txt
.\.venv\Scripts\python.exe app.py
```

Then open http://127.0.0.1:8050.

**Limits:** 100 MB per file. Files are processed on your own computer, but the area covered by vector data is sent to OpenStreetMap's Overpass service and, if needed, to Overture Maps, to fetch buildings and streets.

**Licence:** the code is under the [MIT](LICENSE) licence. OpenStreetMap data remains under the ODbL.
