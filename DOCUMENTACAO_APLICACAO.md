# Documentacao da Aplicacao GDAL Studio

## 1. Visao geral

GDAL Studio e uma aplicacao web local em Dash para trabalhar com dados geoespaciais usando GDAL/OGR/OSR em Python. A aplicacao permite carregar ficheiros raster e vetoriais, inspecionar metadados, visualizar mapas, comparar pontos e poligonos, consultar contexto externo e executar operacoes comuns de processamento.

Endereco local padrao:

```text
http://127.0.0.1:8050
```

Ponto de entrada:

```text
app.py
```

## 2. Ficheiros principais

| Ficheiro | Papel |
| --- | --- |
| `app.py` | Interface Dash, layout, callbacks, downloads e servidor. |
| `gdal_env.py` | Usa os dados GDAL/PROJ do proprio pacote, mesmo com `PROJ_LIB` de outro programa. |
| `gdal_service.py` | Leitura de uploads, validacao, extracao segura, inspecao raster/vetor e criacao de mapas. |
| `operations_service.py` | Operacoes de processamento vetorial e raster com GDAL/OGR. |
| `osm_service.py` | Consulta de edificios/ruas/endereco no OpenStreetMap via Overpass. |
| `overture_service.py` | Consulta opcional de dados Overture Maps. |
| `api_catalog.py` | Catalogo pesquisavel de APIs GDAL, OGR, OSR e algoritmos implementados. |
| `assets/styles.css` | Estilos responsivos da aplicacao. |
| `tests/` | Testes automatizados para servicos e callbacks principais. |

## 3. Arranque da aplicacao

Na pasta do projeto:

```powershell
.\.venv\Scripts\python.exe app.py
```

Depois abra:

```text
http://127.0.0.1:8050
```

O ficheiro `app.py` termina com:

```python
app.run(debug=False)
```

A porta padrao e a `8050`. Para usar outra, definir a variavel de ambiente `PORT` antes de arrancar.

## 4. Dependencias

Dependencias principais:

- `dash`
- `plotly`
- `numpy`
- `pyarrow`
- `overturemaps`
- `GDAL`

Instalacao Windows sugerida:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-windows-py311.txt
```

O ficheiro `requirements-windows-py311.txt` instala tambem um wheel GDAL compilado para Python 3.11 no Windows. Em Conda, use:

```powershell
conda env create -f environment.yml
conda activate gdal-dash
python app.py
```

## 5. Interface principal

A aplicacao tem duas areas principais:

- `Visualizador`: upload, pre-visualizacao, atributos, metadados e workbench.
- `Catalogo GDAL / OGR`: catalogo pesquisavel de operacoes, APIs e utilitarios.

No visualizador, o utilizador pode carregar um dataset principal e, opcionalmente, uma camada de poligonos para analise espacial.

## 6. Uploads suportados

Formatos suportados no fluxo de inspecao:

- GeoTIFF: `.tif`, `.tiff`
- VRT: `.vrt`
- GeoJSON: `.geojson`, `.json`
- GeoPackage: `.gpkg`
- Shapefile: `.zip` ou conjunto `.shp`, `.dbf`, `.shx`, com `.prj`/`.cpg` opcionais
- CSV com coordenadas, convertido internamente para GeoPackage quando aplicavel

Limites definidos em `gdal_service.py`:

| Constante | Valor | Uso |
| --- | --- | --- |
| `MAX_UPLOAD_BYTES` | 100 MB | Limite maximo por upload. |
| `MAX_VECTOR_FEATURES` | 2.000 | Limite de features para preview vetorial. |
| `MAX_TABLE_ROWS` | 200 | Limite de linhas na tabela de atributos. |
| `RASTER_PREVIEW_SIZE` | 1.000 | Tamanho maximo aproximado do preview raster. |

Uploads sao processados em diretorios temporarios e removidos depois de cada operacao.

## 7. Visualizacao e inspecao

### Raster

Para rasters, a aplicacao usa GDAL para:

- abrir datasets com `gdal.OpenEx`;
- obter metadados com `gdal.Info(..., format="json")`;
- ler bandas com `Band.ReadAsArray`;
- gerar preview com Plotly;
- calcular estatisticas por banda quando disponiveis.

### Vetor

Para vetores, a aplicacao usa OGR para:

- listar camadas;
- ler schema e atributos;
- calcular extensao;
- transformar geometria para EPSG:4326 quando necessario;
- gerar mapa interativo;
- mostrar amostra de atributos em tabela.

### Mapas

O fundo dos mapas e o OpenStreetMap. Ha controlos de camada para:

- poligonos;
- ruas;
- enderecos.

## 8. Analise de pontos e poligonos

O fluxo de analise combina uma camada de pontos, como enderecos, com uma camada de poligonos, como lotes ou edificios.

Quando o segundo upload nao e fornecido, a aplicacao calcula a bbox dos pontos e consulta edificios do OpenStreetMap via Overpass, desde que a area esteja dentro dos limites de seguranca.

Resultados analiticos:

- visao geral;
- intersecoes;
- pontos sem poligono;
- poligonos sem ponto.

Cada resultado pode ser exportado em GeoPackage.

## 9. Workbench GDAL

O workbench oferece ferramentas para processamento vetorial e raster.

### Ferramentas vetoriais

- Converter formato.
- Reprojetar para outro SRS.
- Recortar por mascara.
- Filtrar por campo, operador e valor.

Formatos de saida vetorial em `operations_service.py`:

- GeoPackage;
- GeoJSON;
- FlatGeobuf;
- ESRI Shapefile;
- KML;
- GML;
- GeoParquet.

### Ferramentas raster

- Converter formato.
- Criar mosaico.
- Calculo entre rasters.
- Recortar por mascara vetorial.
- Reprojetar.
- Gerar composicao espectral RGB.

Formatos raster suportados:

- GeoTIFF;
- COG.

Calculos raster implementados:

- soma;
- diferenca;
- produto;
- razao;
- indice normalizado, por exemplo NDVI.

Os valores sao convertidos para 64 bits antes do calculo, para nao exceder o tipo de imagens de 8 ou 16 bits.

## 10. Catalogo GDAL / OGR

O catalogo em `api_catalog.py` lista referencias de:

- APIs GDAL;
- APIs OGR;
- APIs OSR;
- algoritmos implementados na aplicacao;
- utilitarios Python.

A interface permite filtrar por categoria e pesquisar por termo.

## 11. Fluxo interno

Fluxo de inspecao:

```text
Usuario
  -> app.py / dcc.Upload
  -> gdal_service.inspect_uploads
  -> validacao de tamanho/extensao
  -> extracao segura quando ZIP
  -> GDAL/OGR abre dataset
  -> DatasetResult
  -> mapas, metricas, tabela e metadados
```

Fluxo de processamento:

```text
Usuario
  -> app.py callback da ferramenta
  -> operations_service
  -> GDAL/OGR processa em diretorio temporario
  -> resultado empacotado
  -> dcc.Download
```

Fluxo de contexto OSM:

```text
Pontos carregados
  -> bbox calculada
  -> validacao de area e span
  -> consulta Overpass
  -> conversao para features GeoJSON
  -> mapa combinado
```

## 12. Seguranca e robustez

Medidas implementadas:

- limite de 100 MB por upload;
- nomes de ficheiro sanitizados;
- extracao ZIP com validacao para impedir path traversal;
- limites de features em previews;
- bloqueio de bbox grande em consultas Overpass;
- falhas de rede OSM nao impedem a visualizacao do dataset principal;
- cache temporaria limitada para downloads de resultados analiticos.

## 13. Testes

Executar:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Os testes cobrem:

- servico GDAL;
- operacoes raster/vetor;
- servico OSM;
- servico Overture;
- callbacks e estrutura da app.

## 14. Erros comuns

| Sintoma | Causa provavel | Acao |
| --- | --- | --- |
| Aviso de bindings GDAL ausentes | GDAL nao esta instalado no ambiente ativo. | Usar `.venv` ou instalar pelo `requirements-windows-py311.txt`/Conda. |
| Coordenada invalida num CSV | Valor vazio ou fora de graus na linha indicada. | Corrigir essa linha. |
| Upload Shapefile falha | Faltam `.shp`, `.dbf` ou `.shx`. | Enviar ZIP completo ou selecionar todos os ficheiros obrigatorios. |
| Consulta OSM bloqueada | Bbox muito grande. | Reduzir a area dos pontos carregados. |
| Preview incompleto | Limite de features/linhas aplicado. | Usar ferramentas de exportacao ou recortar antes de visualizar. |
| Erro em reprojecao | SRS invalido ou ausente. | Usar EPSG valido, por exemplo `EPSG:4326` ou `EPSG:3763`. |

## 15. Manutencao

- Para adicionar formatos vetoriais, atualizar `VECTOR_FORMATS` em `operations_service.py`.
- Para adicionar presets de bandas, atualizar `BAND_PRESETS`.
- Para adicionar calculos raster, atualizar `RASTER_CALCULATIONS` e a logica de `raster_calculate`.
- Para alterar limites de upload/preview, atualizar constantes em `gdal_service.py`.
- Para alterar estilos, editar `assets/styles.css`.
- Para alterar catalogo/documentacao interna de APIs, editar `api_catalog.py`.

## 16. Resumo para utilizadores

1. Inicie a aplicacao.
2. Abra `http://127.0.0.1:8050`.
3. Carregue um dataset raster ou vetorial.
4. Veja metricas, mapa, atributos e metadados.
5. Opcionalmente carregue poligonos para analise espacial.
6. Use o workbench para converter, reprojetar, recortar ou calcular novos produtos.
7. Descarregue os resultados gerados.
