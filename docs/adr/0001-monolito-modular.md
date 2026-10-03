# ADR 0001: Monolito modular con tres procesos

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

La demo tenía un gateway que lanzaba un servidor MCP por subproceso en cada petición. El caso real necesita API, MCP remoto, panel, jobs y scheduler, y se va a operar en un único VPS.

## Decisión

Una sola imagen y un solo paquete `app/` con capas (adaptadores → servicios → dominio puro → infraestructura), ejecutada como `api`, `worker` y `scheduler`. Nada de microservicios por servidor MCP.

## Consecuencias

Despliegue y operación simples, y un único artefacto que versionar. El worker escala de forma independiente (`--scale worker=N`). Si en el futuro hiciera falta, los límites entre capas permiten extraer servicios.
