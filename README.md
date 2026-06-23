# CSV Dataset Comparator

Herramienta de línea de comandos para comparar dos archivos CSV grandes y generar un informe HTML con diferencias de estructura, cantidad de filas, columnas, duplicados y contenido.

## Objetivo

Este proyecto resuelve un caso habitual en procesos de datos: validar que una copia, migración o reproceso de un dataset conserva la información esperada. El script permite comparar archivos completos o comparar por clave de negocio, excluyendo columnas técnicas como fechas de actualización.

## Características

- Comparación de headers y columnas faltantes o adicionales.
- Comparación de filas por huella/hash para archivos grandes.
- Modo de comparación por clave.
- Exclusión de columnas dinámicas.
- Reporte HTML navegable.
- Uso de biblioteca estándar de Python, con `tqdm` opcional para progreso.

## Requisitos

- Python 3.10 o superior.
- Opcional: `tqdm` para barra de progreso.

```bash
pip install tqdm
```

## Uso rápido

```bash
python compare_dna_csv.py samples/original.csv samples/copy.csv --salida reporte.html
```

Comparar por clave y excluir una columna dinámica:

```bash
python compare_dna_csv.py samples/original.csv samples/copy.csv --por-clave id --excluir-columnas updated_at --salida reporte.html
```

## Estructura

```text
.
├── compare_dna_csv.py
├── requirements.txt
├── samples/
│   ├── original.csv
│   └── copy.csv
└── README.md
```

## Seguridad y datos

Los CSV reales no deben subirse al repositorio. El `.gitignore` excluye `*.csv` por defecto y solo permite los archivos sintéticos dentro de `samples/`.
