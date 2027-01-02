# Changelog

## [0.2.4](https://github.com/jaisato/mcp_fastmcp_demo/compare/repopulse-v0.2.3...repopulse-v0.2.4) (2027-01-02)


### 🐛 Correcciones

* **deps:** upgrade FastMCP 4 and mcp 2 so Dependabot can resolve ([#77](https://github.com/jaisato/mcp_fastmcp_demo/issues/77)) ([83f56f8](https://github.com/jaisato/mcp_fastmcp_demo/commit/83f56f8863e975fc963bbae959d31b1341e449c8))

## [0.2.3](https://github.com/jaisato/mcp_fastmcp_demo/compare/repopulse-v0.2.2...repopulse-v0.2.3) (2026-12-23)


### 🐛 Correcciones

* **security:** unblock pip-audit until Pillow 13.1.0 is published ([#61](https://github.com/jaisato/mcp_fastmcp_demo/issues/61)) ([826288a](https://github.com/jaisato/mcp_fastmcp_demo/commit/826288ab38f5145cdee834f8b0c6e7fd8529def7))

## [0.2.2](https://github.com/jaisato/mcp_fastmcp_demo/compare/repopulse-v0.2.1...repopulse-v0.2.2) (2026-12-16)


### 🐛 Correcciones

* **security:** resolve CodeQL hashing and path-injection alerts ([#58](https://github.com/jaisato/mcp_fastmcp_demo/issues/58)) ([143abb1](https://github.com/jaisato/mcp_fastmcp_demo/commit/143abb1663cd16fa35dd40b1debb1e2bb2a60b06))

## [0.2.1](https://github.com/jaisato/mcp_fastmcp_demo/compare/repopulse-v0.2.0...repopulse-v0.2.1) (2026-12-06)


### 🐛 Correcciones

* **deploy:** Deploy solo despliega lo que Release publica y las órdenes manuales usan la imagen desplegada ([#57](https://github.com/jaisato/mcp_fastmcp_demo/issues/57)) ([acc1aa0](https://github.com/jaisato/mcp_fastmcp_demo/commit/acc1aa05be9423298d53cdc0a4801073eeffc8f9))
* **deploy:** Postgres 19 en compose, producción e imagen de copias, y copias que vuelven a ejecutarse ([#52](https://github.com/jaisato/mcp_fastmcp_demo/issues/52)) [skip ci] ([9327d2e](https://github.com/jaisato/mcp_fastmcp_demo/commit/9327d2e0ba67c8e0174605953bda2458ba89a836))
* **deploy:** producción arranca sana (red de salida, healthcheck de worker y scheduler, copias reconstruidas) y el worker deja de morir en reposo ([#53](https://github.com/jaisato/mcp_fastmcp_demo/issues/53)) [skip ci] ([8352d1d](https://github.com/jaisato/mcp_fastmcp_demo/commit/8352d1d5743231aa5ab182af050abefa5db1311e))
* **github:** seguir las redirecciones de repos renombrados y no tomar una 301 por el repositorio (+4) ([#40](https://github.com/jaisato/mcp_fastmcp_demo/issues/40)) [skip ci] ([30b6d1b](https://github.com/jaisato/mcp_fastmcp_demo/commit/30b6d1b0b944eaa7a20aae1837e51a75a2e2146a))
* **llm:** un resumen cortado por max_tokens o rechazado por el modelo ya no se publica ([52b3eb2](https://github.com/jaisato/mcp_fastmcp_demo/commit/52b3eb2e11e5dd93cb3d149bd454a14ba208038c))
* purga de ventanas cerradas en el limitador en memoria y cota de tamaño antes de decodificar base64 ([0c93c4d](https://github.com/jaisato/mcp_fastmcp_demo/commit/0c93c4d5d5b51306c720bc6a8a2212c4882f0f59))
* **scheduler:** una programación cuyo cron ya no se puede planificar no bloquea a las demás (+3) ([#56](https://github.com/jaisato/mcp_fastmcp_demo/issues/56)) ([9e7a6ab](https://github.com/jaisato/mcp_fastmcp_demo/commit/9e7a6abf7653808c92511ec238c49ce9a016ca0a))
* **schedules:** un cron sin ninguna fecha posible (31 de febrero) da 422 en vez de 500 ([30a4838](https://github.com/jaisato/mcp_fastmcp_demo/commit/30a4838fe3906a248fb9a5d2d26d862ae91ed705))
* **security:** la conversión documental corre en un proceso con plazo (Markdown cuadrático) (+2) ([#41](https://github.com/jaisato/mcp_fastmcp_demo/issues/41)) [skip ci] ([472409b](https://github.com/jaisato/mcp_fastmcp_demo/commit/472409becf89e0e4ddf052debe0b1ab52001a342))

## [0.2.0](https://github.com/jaisato/mcp_fastmcp_demo/compare/repopulse-v0.1.0...repopulse-v0.2.0) (2026-10-15)


### ✨ Funcionalidad

* RepoPulse, informes de ingeniería desde GitHub por MCP, API REST y panel web ([c22df9a](https://github.com/jaisato/mcp_fastmcp_demo/commit/c22df9a2dbd9937ef0e7bff1807f208afdf75be1))
* RepoPulse, informes de ingeniería desde GitHub por MCP, API REST y panel web ([2cff159](https://github.com/jaisato/mcp_fastmcp_demo/commit/2cff159ea56d0b274f0d57ca7206e17c7ec0522d))


### 🐛 Correcciones

* acotar mcp&lt;2/fastmcp&lt;4 y devolver 502 cuando la herramienta MCP falla ([aecc8d6](https://github.com/jaisato/mcp_fastmcp_demo/commit/aecc8d60ae8945753bce2ef20302b2b78aec2602))
* acotar mcp&lt;2/fastmcp&lt;4 y devolver 502 cuando la herramienta MCP falla ([e38d5a2](https://github.com/jaisato/mcp_fastmcp_demo/commit/e38d5a2f4838bb6ac4065aa4d28b74f11c9159d3))
* **api:** reject '.' and '..' as repo at the gateway (422, not 502) ([658f38b](https://github.com/jaisato/mcp_fastmcp_demo/commit/658f38bfc8262f5dfce4e4fa3ac50b2539de7f60))
* **compose:** publicar los puertos del stack local solo en 127.0.0.1 ([c85f8ae](https://github.com/jaisato/mcp_fastmcp_demo/commit/c85f8aebebdd471d6e4fa483ffce3e5e0380620a))
* **compose:** publicar los puertos del stack local solo en 127.0.0.1 ([a822e2a](https://github.com/jaisato/mcp_fastmcp_demo/commit/a822e2ab111c7e37f3116c1244ed847466c8b18b))
* **deploy:** el marcador de SECRET_KEY de producción ya no pasa la validación ([217383e](https://github.com/jaisato/mcp_fastmcp_demo/commit/217383e0d0eecfa7ab7c2492256aa2a7f1112f77))
* **docker:** aplicar las actualizaciones de seguridad de Debian al construir ([1522bd1](https://github.com/jaisato/mcp_fastmcp_demo/commit/1522bd141e8ad5b93545c86bcf6c3fdf56513c39))
* portar a RepoPulse el techo mcp&lt;2 y el contrato de errores de la PR [#2](https://github.com/jaisato/mcp_fastmcp_demo/issues/2) ([c558ec0](https://github.com/jaisato/mcp_fastmcp_demo/commit/c558ec08d318b533a8ba9021848d4d39842203c8))
* versionar el paquete app/storage, que .gitignore ocultaba ([0aa6093](https://github.com/jaisato/mcp_fastmcp_demo/commit/0aa60939442286e75fdfbc8b09b34a8caab99b53))
