# ADR 0005: Artefactos en S3-compatible: RustFS en local y S3 gestionado en producción

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

Los PDFs/DOCX deben sobrevivir a los redeploys y descargarse sin pasar por la API. MinIO dejó de publicar imágenes de la edición community.

## Decisión

El código solo habla la API S3 (boto3). En local se usa RustFS 1.0 (Apache-2.0) y en producción un S3 gestionado (Hetzner, DO Spaces, R2 o AWS). Descargas con URL firmada generada con el endpoint público. Existe `STORAGE_BACKEND=local` para tests y despliegues mínimos.

## Consecuencias

Sin lock-in de proveedor y backups del bucket delegados al proveedor. Las URLs firmadas caducan (máximo 7 días en SigV4); los enlaces de las entregas remiten además al panel.
