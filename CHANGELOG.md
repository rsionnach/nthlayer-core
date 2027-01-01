# Changelog — nthlayer-core (Tier 1)

This file narrates the build sequence behind the initial state of this repository,
in prose. The repository was created from working code that had been developed
across the ecosystem under the v1.5 epic plan; we did not reconstruct phase-by-phase
git history because that history did not exist as commits at the time the work
was being done. This narrative is the honest substitute.

## [5.9.0](https://github.com/rsionnach/nthlayer-core/compare/v5.8.0...v5.9.0) (2027-01-01)


### Features

* log a state save refused for its lease · opensrm-3fw1 ([126dce1](https://github.com/rsionnach/nthlayer-core/commit/126dce183b7719b1ce5da8a13c6a3661c072ff26))
* read the verdicts naming a verdict by a relation · opensrm-62qy ([1675f1f](https://github.com/rsionnach/nthlayer-core/commit/1675f1f7b12c37b8facd77053089f132539265ef))
* refuse a state save from a process without its lease · opensrm-3fw1 ([15aa3de](https://github.com/rsionnach/nthlayer-core/commit/15aa3debb16df702d97699a8871c920b49a8366e))
* serve a latency SLO's bound in /manifests · opensrm-m88zk ([cb019ca](https://github.com/rsionnach/nthlayer-core/commit/cb019ca2615ab71777e79643b19aa54d84ea32b3))

## [5.8.0](https://github.com/rsionnach/nthlayer-core/compare/v5.7.3...v5.8.0) (2026-12-31)


### Features

* one case filter that returns every open case [opensrm-m1kgg] ([aa945af](https://github.com/rsionnach/nthlayer-core/commit/aa945af074a714a7b7bed168d1e9aecd8dce9991))

## [5.7.3](https://github.com/rsionnach/nthlayer-core/compare/v5.7.2...v5.7.3) (2026-12-31)


### Bug Fixes

* count a blank outcome id as not sent [opensrm-jm60b] ([6f4a596](https://github.com/rsionnach/nthlayer-core/commit/6f4a59648cd10858d55dd1c535a7f01fafe91f97))
* find a case whose lease expired as pending [opensrm-r544r] ([174e7f0](https://github.com/rsionnach/nthlayer-core/commit/174e7f039770ba8ec86ca94c85cbc3e7d02fb654))
* refuse by name a verdict field no row can take [opensrm-jm60b] ([b1e2d88](https://github.com/rsionnach/nthlayer-core/commit/b1e2d8836f5d78c81f67fefdd8094d173c4d9d19))

## [5.7.2](https://github.com/rsionnach/nthlayer-core/compare/v5.7.1...v5.7.2) (2026-12-30)


### Documentation

* fold in the advisory reads' notes · opensrm-sut3q ([c84ae66](https://github.com/rsionnach/nthlayer-core/commit/c84ae661fb1352696aed95aa2c6d6e3c5cdbc487))
* fold in the advisory reads' notes · opensrm-u6d91 ([0780ae8](https://github.com/rsionnach/nthlayer-core/commit/0780ae884c4c00bf4e9fd991b2362b9b10ab1a18))

## [5.7.1](https://github.com/rsionnach/nthlayer-core/compare/v5.7.0...v5.7.1) (2026-12-30)


### Bug Fixes

* a database error is not last_seq 0 [opensrm-ja4ai] ([e5f7fb8](https://github.com/rsionnach/nthlayer-core/commit/e5f7fb8d5e5c5314d76b5f86494324c2311cca9e))
* one unsendable record never breaks a read [opensrm-9jk3v] ([55625f8](https://github.com/rsionnach/nthlayer-core/commit/55625f83d59232a98be5c5e935b609fc499c3acd))


### Documentation

* fold in the advisory reads' notes [opensrm-9jk3v] ([d303f36](https://github.com/rsionnach/nthlayer-core/commit/d303f36223361a5141642237bf24ff22b57f6e42))

## [5.7.0](https://github.com/rsionnach/nthlayer-core/compare/v5.6.5...v5.7.0) (2026-12-28)


### Features

* read a feed row's record with the feed [opensrm-ppv4y] ([aa2e0ff](https://github.com/rsionnach/nthlayer-core/commit/aa2e0fff7beeace0974c7863b3dc191d84014076))


### Documentation

* point every feed description at include=record [opensrm-ppv4y] ([f838079](https://github.com/rsionnach/nthlayer-core/commit/f8380793cd0889befa13a454aae086f598fa3402))
* say when a feed row's record is null [opensrm-ppv4y] ([e1df5fb](https://github.com/rsionnach/nthlayer-core/commit/e1df5fb247a608208e62b7c6039a50d8511cac3b))

## [5.6.5](https://github.com/rsionnach/nthlayer-core/compare/v5.6.4...v5.6.5) (2026-12-23)


### Bug Fixes

* huge int dependency availability no longer overflows (opensrm-sgyg) ([4da8b06](https://github.com/rsionnach/nthlayer-core/commit/4da8b06e9150f1d0c60259455f7351b0ccea7df4))


### Documentation

* advisory fold-in for the availability overflow (opensrm-sgyg) ([31ed82f](https://github.com/rsionnach/nthlayer-core/commit/31ed82fa7cf5c9cb3b395b41624d660be7712c19))

## [5.6.4](https://github.com/rsionnach/nthlayer-core/compare/v5.6.3...v5.6.4) (2026-12-23)


### Bug Fixes

* lease name contract and change-feed edge cases (opensrm-je63) ([9d61e97](https://github.com/rsionnach/nthlayer-core/commit/9d61e9782484f20579c2c519ef5c8b302971d100))


### Code Refactoring

* advisory fold-in for leases and the feed (opensrm-je63) ([7c74f9a](https://github.com/rsionnach/nthlayer-core/commit/7c74f9a7aa2c207322fa511f21e3a3130dfbab4d))

## [5.6.3](https://github.com/rsionnach/nthlayer-core/compare/v5.6.2...v5.6.3) (2026-12-23)


### Bug Fixes

* serve catalogue dependencies as declared (opensrm-xjrp) ([46b7ce4](https://github.com/rsionnach/nthlayer-core/commit/46b7ce4058dc318e11c3f976f32210cc71f64287))


### Code Refactoring

* advisory fold-in for catalogue dependencies (opensrm-xjrp) ([634ed03](https://github.com/rsionnach/nthlayer-core/commit/634ed03d843efc515a1800e60721fcf83ac33f09))

## [5.6.2](https://github.com/rsionnach/nthlayer-core/compare/v5.6.1...v5.6.2) (2026-12-23)


### Bug Fixes

* refuse mistyped priority inputs and blank fields (opensrm-h45f) ([f7a9b46](https://github.com/rsionnach/nthlayer-core/commit/f7a9b46ea7d2f7038291dbc4c1d6cae28ea6e30e))


### Code Refactoring

* one type table for optional case fields (opensrm-h45f) ([ff1566c](https://github.com/rsionnach/nthlayer-core/commit/ff1566c15a19cd5ee78614f39b468a0bb97d632f))

## [5.6.1](https://github.com/rsionnach/nthlayer-core/compare/v5.6.0...v5.6.1) (2026-12-23)


### Documentation

* fold in advisory clarity and excellence notes · opensrm-8tzc ([e7ee9e3](https://github.com/rsionnach/nthlayer-core/commit/e7ee9e3321a017b7ca694afb3d0ca37d1f74c990))
* version pinning and licence in deploying.md (opensrm-tu04.2.3) ([d83d1b4](https://github.com/rsionnach/nthlayer-core/commit/d83d1b407c1f8308733fbf604f71939fa8b5870d))

## [5.6.0](https://github.com/rsionnach/nthlayer-core/compare/v5.5.1...v5.6.0) (2026-12-23)


### Features

* catalogue serves dependency guarantees (opensrm-sxur) ([b1d2f11](https://github.com/rsionnach/nthlayer-core/commit/b1d2f119f084002758f7b85d135f19e7a757ad4e))


### Documentation

* fold in advisory clarity and excellence notes · opensrm-sxur ([0716151](https://github.com/rsionnach/nthlayer-core/commit/0716151344e0027df89c648408e7269f33af7111))

## [5.5.1](https://github.com/rsionnach/nthlayer-core/compare/v5.5.0...v5.5.1) (2026-12-23)


### Bug Fixes

* refuse null and non-string intake fields with 422 (opensrm-zkce) ([502b746](https://github.com/rsionnach/nthlayer-core/commit/502b746928363a485e0a7b3dfc874734baa5d18a))


### Documentation

* fold in advisory clarity and excellence notes · opensrm-zkce ([c802732](https://github.com/rsionnach/nthlayer-core/commit/c8027325749f93ec52bdd005765117bcb15bb544))

## [5.5.0](https://github.com/rsionnach/nthlayer-core/compare/v5.4.0...v5.5.0) (2026-12-23)


### Features

* scheduled retention, /ready, non-canonical count (opensrm-23ut) ([43300b8](https://github.com/rsionnach/nthlayer-core/commit/43300b845510422069451f5a9de330848e8a719f))


### Documentation

* fold in advisory clarity and excellence notes · opensrm-23ut ([5d57c01](https://github.com/rsionnach/nthlayer-core/commit/5d57c019bc529eff9d812d52be1a4196aa6509f1))

## [5.4.0](https://github.com/rsionnach/nthlayer-core/compare/v5.3.0...v5.4.0) (2026-12-23)


### Features

* /manifests serves owner pointers and ratio sources · opensrm-7vqd ([8664d03](https://github.com/rsionnach/nthlayer-core/commit/8664d030d0751d6d048a4cf3e920b7d50e58dafa))


### Code Refactoring

* advisory tidy-ups · opensrm-7vqd ([eae50ec](https://github.com/rsionnach/nthlayer-core/commit/eae50ec0fe2c12dcd729ff881d3fe79264443697))

## [5.3.0](https://github.com/rsionnach/nthlayer-core/compare/v5.2.0...v5.3.0) (2026-12-23)


### Features

* GET /events serves the change feed with long-poll · opensrm-8fn6 ([6afaf14](https://github.com/rsionnach/nthlayer-core/commit/6afaf1417fee27a145c9bb3b84890ea06253c18e))
* named leases at /leases/{name}; case lease keyed · opensrm-s85o ([eeb45ff](https://github.com/rsionnach/nthlayer-core/commit/eeb45ff6dcb04af600ac07110702fe0413b4af1f))
* the store appends a change feed row in each write · opensrm-8fn6 ([6fe4d95](https://github.com/rsionnach/nthlayer-core/commit/6fe4d954606f52e05d96261d69d147b54c9a6b56))


### Documentation

* advisory tidy-ups · opensrm-emlf.1 ([b11af44](https://github.com/rsionnach/nthlayer-core/commit/b11af44841a318af0031c2fa6e2b59fd96087f20))
* the change feed and named leases · opensrm-emlf.1 ([d00b70d](https://github.com/rsionnach/nthlayer-core/commit/d00b70d5cc99369ab0380446b9a8dad96249980c))

## [5.2.0](https://github.com/rsionnach/nthlayer-core/compare/v5.1.1...v5.2.0) (2026-12-22)


### Features

* answer a repeated identical put 200 duplicate · opensrm-rmf9 ([0259aea](https://github.com/rsionnach/nthlayer-core/commit/0259aea76dcd3cd02d4644af2113aa199e1f8c6d))


### Bug Fixes

* log a reused id's 409 as record_conflict · opensrm-gidb ([28e40be](https://github.com/rsionnach/nthlayer-core/commit/28e40bea15fe46ec3ed7350fb6001b75adcf7d27))
* refuse outcome and reversal children on POST /verdicts · opensrm-bjlu ([f60abd9](https://github.com/rsionnach/nthlayer-core/commit/f60abd9c154ec9bffd792731395b6c6d89993910))


### Documentation

* write-path intake in OpenAPI and the docs · opensrm-gidb ([60633d9](https://github.com/rsionnach/nthlayer-core/commit/60633d9944115170a3b51abc2532357d9e5a3335))

## [5.1.1](https://github.com/rsionnach/nthlayer-core/compare/v5.1.0...v5.1.1) (2026-12-22)


### Bug Fixes

* compare stored times as instants, schema 1.9.0 · opensrm-urxy ([bfe3a8d](https://github.com/rsionnach/nthlayer-core/commit/bfe3a8dd087bd251e94d9b7ebfd233d9d19e261b))
* refuse an outcome unless pending in effect · opensrm-c4f3 ([719ed92](https://github.com/rsionnach/nthlayer-core/commit/719ed929fe455da7cecb1b2f8100b6007951d015))
* retry the WAL switch while the database is locked · opensrm-gbuc ([a0d5a95](https://github.com/rsionnach/nthlayer-core/commit/a0d5a95586528ba488e303c33e6e3f63aa0ae1da))


### Documentation

* advisory fold-ins for the store fixes · opensrm-brkd ([c8abd6e](https://github.com/rsionnach/nthlayer-core/commit/c8abd6e9ebf413382ee0fac72e7d67be3960c478))

## [5.1.0](https://github.com/rsionnach/nthlayer-core/compare/v5.0.0...v5.1.0) (2026-12-22)


### Features

* only an operator may post an approval; upgrading from 5.0.0, give every Bench token the operator role (opensrm-mleh) ([181c753](https://github.com/rsionnach/nthlayer-core/commit/181c753d1fad4904e43d3cb2082b12050a397026))
* record who wrote rows with no body, schema 1.8.0 (opensrm-gzbq) ([181c753](https://github.com/rsionnach/nthlayer-core/commit/181c753d1fad4904e43d3cb2082b12050a397026))


### Documentation

* advisory fold-ins for the floor-tag CI · opensrm-nzs2.2 ([bc63020](https://github.com/rsionnach/nthlayer-core/commit/bc63020cd980d3b3511d41b76cabede465e5e885))

## [5.0.0](https://github.com/rsionnach/nthlayer-core/compare/v4.6.1...v5.0.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* `nthlayer-core serve` binds 127.0.0.1 by default, and a non-loopback bind (the container image's `--host 0.0.0.0` included) now refuses to start, exit 2, unless NTHLAYER_CORE_TOKENS_FILE names a tokens file or `--insecure-no-auth` is passed. With a tokens file every route but /health needs `Authorization: Bearer <token>`. To upgrade a deployment, write a tokens file and mount it (docs/deploying.md, "Authentication"), or pass --insecure-no-auth to keep the old open behaviour on a trusted network.

### Features

* bearer-token principals, roles and recorded_by · opensrm-xgm4 ([624e8ec](https://github.com/rsionnach/nthlayer-core/commit/624e8ec6dbbcf510397782a2c92c77243d4337ce))
* core needs a token to serve off loopback · opensrm-xgm4 ([f215e8e](https://github.com/rsionnach/nthlayer-core/commit/f215e8e3979d42c239e9b124a29b3a5002c01c48))


### Code Refactoring

* fold advisory notes into auth · opensrm-xgm4 ([fba5ef0](https://github.com/rsionnach/nthlayer-core/commit/fba5ef05104334b4959e7dd396fec6a2c5961044))
* one helper for the tokens-file path · opensrm-xgm4 ([a7ee3cd](https://github.com/rsionnach/nthlayer-core/commit/a7ee3cd1a3f3d0934a2cd6101a41ac2d4b77d30a))


### Documentation

* full container args for --insecure-no-auth · opensrm-xgm4 ([9bd9cf9](https://github.com/rsionnach/nthlayer-core/commit/9bd9cf927d8608c7fd5edc74218bb7e42957b3ba))

## [4.6.1](https://github.com/rsionnach/nthlayer-core/compare/v4.6.0...v4.6.1) (2026-12-20)


### Documentation

* fold advisory notes into the floor comments · opensrm-wb6v.3 ([44eed26](https://github.com/rsionnach/nthlayer-core/commit/44eed26c1e1f4c298d3b93dc4ee4829ab07d8f2f))
* note the 5.25.0 floor in the dependency comment · opensrm-smu6 ([61b7e98](https://github.com/rsionnach/nthlayer-core/commit/61b7e983ba731ab0b77c41c1ff6fa0a39dbabcb8))

## [4.6.0](https://github.com/rsionnach/nthlayer-core/compare/v4.5.0...v4.6.0) (2026-12-14)


### Features

* a not-open override gets its own 422 code (opensrm-921s) ([fa825c5](https://github.com/rsionnach/nthlayer-core/commit/fa825c5c1dd7d9ab8e99c5367f88609fa2751b40))


### Documentation

* advisory fold-in for the not-open log note (opensrm-j6n1) ([27058f1](https://github.com/rsionnach/nthlayer-core/commit/27058f153e4fdb325d662128359202fd73e48735))
* advisory fold-ins for the not-open 422 (opensrm-921s) ([aedf281](https://github.com/rsionnach/nthlayer-core/commit/aedf2810b7fa56e45e2aa91426f4ccafc8796efb))
* name the not-open log event and invalid_json 422 (opensrm-j6n1) ([a51cab6](https://github.com/rsionnach/nthlayer-core/commit/a51cab67c849fb2b35dd98cc0691236bbaee4250))

## [4.5.0](https://github.com/rsionnach/nthlayer-core/compare/v4.4.4...v4.5.0) (2026-12-12)


### Features

* outcome children drop the top-level mirror (opensrm-i0jq) ([a2de142](https://github.com/rsionnach/nthlayer-core/commit/a2de1428817359225f9b455d5850ce8eee900e2b))


### Documentation

* fold in advisory wording fixes (opensrm-i0jq) ([a3525b8](https://github.com/rsionnach/nthlayer-core/commit/a3525b8524ec3f9779c99b5e2896af62e5ef4f5a))

## [4.4.4](https://github.com/rsionnach/nthlayer-core/compare/v4.4.3...v4.4.4) (2026-12-12)


### Bug Fixes

* POST /changes refuses a short component: ref (opensrm-pmmz) ([bd4f570](https://github.com/rsionnach/nthlayer-core/commit/bd4f5702542b173a2fdb0672a50bb429ebf575d1))


### Documentation

* advisory fold-in from the opensrm-415r gate ([cd61251](https://github.com/rsionnach/nthlayer-core/commit/cd61251400329885c7230756b0c6179cdb36a970))
* advisory fold-ins for the short-ref 422 (opensrm-pmmz) ([62a2322](https://github.com/rsionnach/nthlayer-core/commit/62a23220b4d88dad396efb141fbc7a50ef3e47cb))

## [4.4.3](https://github.com/rsionnach/nthlayer-core/compare/v4.4.2...v4.4.3) (2026-12-11)


### Bug Fixes

* import common's public override names (opensrm-dnwp) ([9201337](https://github.com/rsionnach/nthlayer-core/commit/9201337a2d290dc08309a9a7aedbbcf25ef1c35e))


### Documentation

* clarity fold-in from the opensrm-dnwp core gate ([027bed8](https://github.com/rsionnach/nthlayer-core/commit/027bed89963f941fa6a38971a793afbd370851a0))

## [4.4.2](https://github.com/rsionnach/nthlayer-core/compare/v4.4.1...v4.4.2) (2026-12-11)


### Bug Fixes

* validate /changes bounds once; log change_conflict (opensrm-8t9x) ([28e1145](https://github.com/rsionnach/nthlayer-core/commit/28e114513f2ee53e67ca86fea28f92b695bf26bb))


### Documentation

* clarity fold-in from the opensrm-8t9x gate ([da5a23f](https://github.com/rsionnach/nthlayer-core/commit/da5a23f8a549cd3035b03c9635f06ed8e443b693))

## [4.4.1](https://github.com/rsionnach/nthlayer-core/compare/v4.4.0...v4.4.1) (2026-12-11)


### Bug Fixes

* retention keeps lineage to an assessment ancestor (opensrm-zg48) ([71ee8ed](https://github.com/rsionnach/nthlayer-core/commit/71ee8ed41eb419de933aa34fe9d1d963a9011ffd))


### Documentation

* advisory fold-in from the opensrm-brms gate ([cf61299](https://github.com/rsionnach/nthlayer-core/commit/cf61299ba1de9be0afe9fa22c5345ecbb600f342))
* clarity fold-in from the opensrm-zg48 gate ([cad63b1](https://github.com/rsionnach/nthlayer-core/commit/cad63b128ee20e75c9d2454d50c66584943d9093))

## [4.4.0](https://github.com/rsionnach/nthlayer-core/compare/v4.3.0...v4.4.0) (2026-12-10)


### Features

* **api:** add /changes (opensrm-l6qh.2) ([ba5885d](https://github.com/rsionnach/nthlayer-core/commit/ba5885d20a5e73682c70b5d6e517e944fed374ed))
* **store:** add changes table (opensrm-l6qh.2) ([0a79de5](https://github.com/rsionnach/nthlayer-core/commit/0a79de5f6554d37b7db6ce8413bc4fed926c974b))


### Documentation

* advisory fold-in for /changes (opensrm-l6qh.2) ([291f2ec](https://github.com/rsionnach/nthlayer-core/commit/291f2ecbf9714a2e4652bd715fd37dd351e84259))

## [4.3.0](https://github.com/rsionnach/nthlayer-core/compare/v4.2.0...v4.3.0) (2026-12-09)


### Features

* /override records a reverses child (opensrm-9pz6) ([f944c2f](https://github.com/rsionnach/nthlayer-core/commit/f944c2f19b6a5592e52af00fb294f003b2ad1a55))


### Documentation

* clarity notes from the opensrm-9pz6 gate ([3ccd918](https://github.com/rsionnach/nthlayer-core/commit/3ccd918ab6be7a53e1151e6a3775dabedaef0b7d))

## [4.2.0](https://github.com/rsionnach/nthlayer-core/compare/v4.1.0...v4.2.0) (2026-12-09)


### Features

* derive outcome in effect from children on reads (opensrm-5lo1) ([2099055](https://github.com/rsionnach/nthlayer-core/commit/2099055278e30d540266e0e91c8fdf741f00760f))
* index relations by kind; retention by kind (opensrm-gz58) ([21eb7c8](https://github.com/rsionnach/nthlayer-core/commit/21eb7c8e5a7371ddcb7a0051c27e3aa647c02d46))
* index retention's frontier and log what it kept (opensrm-lc9h) ([815a354](https://github.com/rsionnach/nthlayer-core/commit/815a354a3fdcdde9205a2b7e37d6d1adcc6609b5))
* retention keeps what a kept verdict reaches (opensrm-ck42) ([67720d9](https://github.com/rsionnach/nthlayer-core/commit/67720d901e381d5c8532df11236f2323af5a40e3))


### Documentation

* advisory notes from the opensrm-gz58 gate ([75a0ab2](https://github.com/rsionnach/nthlayer-core/commit/75a0ab2e9e8c61adfcca0831c1d9a47ba51c19e5))
* define the retention log fields (opensrm-lc9h) ([d2388df](https://github.com/rsionnach/nthlayer-core/commit/d2388dffbcb06c44be75f8cb7916d40c58219a29))
* fold entrypoint warning into the 3.x upgrade note (opensrm-92z3) ([f78c186](https://github.com/rsionnach/nthlayer-core/commit/f78c1869d3136ef9488873c43b89e3ff72fcdea5))
* note reads mask an in-place override (opensrm-5lo1) ([072c4ac](https://github.com/rsionnach/nthlayer-core/commit/072c4ac972459478bd5f96102bbbcb0ebcc69e62))
* scope the retention guarantee; tidy closure test docstrings ([39a00a6](https://github.com/rsionnach/nthlayer-core/commit/39a00a6f3e5685d72551399206e0f479332eaf06))
* state the legacy outcome-child rule exactly (opensrm-5lo1) ([b258fc4](https://github.com/rsionnach/nthlayer-core/commit/b258fc4d1dc7a0cd4bcdaaf54c490975c59cbc68))
* warn operators to update nthlayer serve entrypoints (opensrm-92z3) ([b70721d](https://github.com/rsionnach/nthlayer-core/commit/b70721d0d7143f3c1ff8b1c84cd4765babc5c943))
* warn operators to update nthlayer serve entrypoints (opensrm-92z3) ([88058cc](https://github.com/rsionnach/nthlayer-core/commit/88058cc2e1419d0d85913877b6a8459d33c6ea02))

## [4.1.0](https://github.com/rsionnach/nthlayer-core/compare/v4.0.12...v4.1.0) (2026-12-07)


### Features

* GET /verdicts order=asc|desc with X-Verdict-Order (opensrm-6imd) ([d70de76](https://github.com/rsionnach/nthlayer-core/commit/d70de76f94f416c40ea6626a92e4ea2faa33e1e3))


### Bug Fixes

* a state nested too deeply is refused, not a 500 (opensrm-youu) ([8db9da3](https://github.com/rsionnach/nthlayer-core/commit/8db9da3a0d900d25e8b398f00323c098fff0c0f3))
* component state is stored whole, as sent (opensrm-youu) ([aa33307](https://github.com/rsionnach/nthlayer-core/commit/aa33307f2381619a162f35d3d10d0850008e4d7c))
* the key check walks without recursion (opensrm-youu) ([5c8f26d](https://github.com/rsionnach/nthlayer-core/commit/5c8f26d1e5b594fdb957ac642488e9c08f7b48ab))

## [4.0.12](https://github.com/rsionnach/nthlayer-core/compare/v4.0.11...v4.0.12) (2026-11-04)


### Bug Fixes

* require nthlayer-common 5.12.0 ([c1de963](https://github.com/rsionnach/nthlayer-core/commit/c1de963f47fa4744a52b64fbcc8135f14aa1f469))

## [4.0.11](https://github.com/rsionnach/nthlayer-core/compare/v4.0.10...v4.0.11) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.11.0 ([da65414](https://github.com/rsionnach/nthlayer-core/commit/da65414b286cf78ecc9666405fa5ee3ceef1c822))
* require nthlayer-common 5.11.0 ([f9da8d5](https://github.com/rsionnach/nthlayer-core/commit/f9da8d5d1d08463e86bef60c61d0896dc20ca7b5))

## [4.0.10](https://github.com/rsionnach/nthlayer-core/compare/v4.0.9...v4.0.10) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.10.1 ([035dbba](https://github.com/rsionnach/nthlayer-core/commit/035dbba13017df514e7ab12435a8a85699aeabf8))
* require nthlayer-common 5.10.1 ([8b3b618](https://github.com/rsionnach/nthlayer-core/commit/8b3b61819653398f32b7843412aefe78f8e5ea73))

## [4.0.9](https://github.com/rsionnach/nthlayer-core/compare/v4.0.8...v4.0.9) (2026-11-02)


### Bug Fixes

* require nthlayer-common 5.10.0 ([a345c66](https://github.com/rsionnach/nthlayer-core/commit/a345c66f13af9dcd7d93dc01f9444d63ff57cfe4))
* require nthlayer-common 5.10.0 ([b31bfe3](https://github.com/rsionnach/nthlayer-core/commit/b31bfe3ac689f53d7b14b96d12d5db5065a020d0))

## [4.0.8](https://github.com/rsionnach/nthlayer-core/compare/v4.0.7...v4.0.8) (2026-11-01)


### Bug Fixes

* require nthlayer-common 5.9.1 ([db1fc4e](https://github.com/rsionnach/nthlayer-core/commit/db1fc4edc7065cc289f52ac3c45698b25fc585e7))
* require nthlayer-common 5.9.1 ([8923a09](https://github.com/rsionnach/nthlayer-core/commit/8923a09c99dc40dde31719096ff9907f1fa00705))

## [4.0.7](https://github.com/rsionnach/nthlayer-core/compare/v4.0.6...v4.0.7) (2026-11-01)


### Bug Fixes

* require nthlayer-common 5.9.0 ([8f92f6c](https://github.com/rsionnach/nthlayer-core/commit/8f92f6c8376bb8c0f836f49e7cd1ad8ab2b5c698))
* require nthlayer-common 5.9.0 ([ea5e917](https://github.com/rsionnach/nthlayer-core/commit/ea5e917576464812f343df719b819db813c158a0))

## [4.0.6](https://github.com/rsionnach/nthlayer-core/compare/v4.0.5...v4.0.6) (2026-10-31)


### Bug Fixes

* require nthlayer-common 5.8.1 ([05b16a2](https://github.com/rsionnach/nthlayer-core/commit/05b16a2afb4b821f4f4c1ee3c81d733905defc49))
* require nthlayer-common 5.8.1 ([04850a5](https://github.com/rsionnach/nthlayer-core/commit/04850a5065babd18bb2bc3fadaa336e35380ace7))

## [4.0.5](https://github.com/rsionnach/nthlayer-core/compare/v4.0.4...v4.0.5) (2026-10-31)


### Bug Fixes

* ship the Apache-2.0 LICENSE and declare it in package metadata (opensrm-bqfj) ([c900f92](https://github.com/rsionnach/nthlayer-core/commit/c900f9219d935a82c5330687b2d76552241d4112))
* ship the Apache-2.0 LICENSE and declare it in package metadata (opensrm-bqfj) ([6a6c677](https://github.com/rsionnach/nthlayer-core/commit/6a6c67747acd41e82fe734b7b41113cb3fce6b7f))

## [4.0.4](https://github.com/rsionnach/nthlayer-core/compare/v4.0.3...v4.0.4) (2026-10-29)


### Bug Fixes

* require nthlayer-common 5.8.0 (opensrm-wo62.4.13) ([668437b](https://github.com/rsionnach/nthlayer-core/commit/668437b6a2d048548639d2663e84ceae821a6c4e))
* require nthlayer-common 5.8.0 (opensrm-wo62.4.13) ([af7da36](https://github.com/rsionnach/nthlayer-core/commit/af7da36114e3fb4f002ab8bc40c3502f4cb09cd6))

## [4.0.3](https://github.com/rsionnach/nthlayer-core/compare/v4.0.2...v4.0.3) (2026-10-28)


### Bug Fixes

* require nthlayer-common 5.6.0 (opensrm-wo62.4.1) ([a91f6cc](https://github.com/rsionnach/nthlayer-core/commit/a91f6cc56f923e62143417e070fab0396eec2877))
* require nthlayer-common 5.6.0 (opensrm-wo62.4.1) ([75395d5](https://github.com/rsionnach/nthlayer-core/commit/75395d5c7c8cc078dd31c7544edd28523f42e6e6))
* require nthlayer-common 5.7.0 (opensrm-wo62.4.7) ([1c455c8](https://github.com/rsionnach/nthlayer-core/commit/1c455c8254093ff50c6f82c4de1b67b3b4c6e7d8))
* require nthlayer-common 5.7.0 (opensrm-wo62.4.7) ([5e64917](https://github.com/rsionnach/nthlayer-core/commit/5e649179b47548add1677dd150d68686dc909f0a))

## [4.0.2](https://github.com/rsionnach/nthlayer-core/compare/v4.0.1...v4.0.2) (2026-10-27)


### Dependencies

* require nthlayer-common 5.5.0 (opensrm-wo62.1) ([d38ffc4](https://github.com/rsionnach/nthlayer-core/commit/d38ffc414b8779d87013f2617cd2f4166342840e))

## [4.0.1](https://github.com/rsionnach/nthlayer-core/compare/v4.0.0...v4.0.1) (2026-10-24)


### Dependencies

* require nthlayer-common 5.4.0 (opensrm-wo62.1) ([013abf0](https://github.com/rsionnach/nthlayer-core/commit/013abf0c420a7afeb2f7158cb0bd9d2d239af702))

## [4.0.0](https://github.com/rsionnach/nthlayer-core/compare/v3.0.2...v4.0.0) (2026-10-23)


### ⚠ BREAKING CHANGES

* **deploying:** upgrading from 3.x in an environment shared with nthlayer-generate removes the `nthlayer` script; reinstall nthlayer-generate afterwards.
* **cli:** the `nthlayer` console script is now `nthlayer-core`. Replace `nthlayer serve` with `nthlayer-core serve`.

### Features

* **cli:** rename console script nthlayer → nthlayer-core (opensrm-dww5) ([53ac90a](https://github.com/rsionnach/nthlayer-core/commit/53ac90aee71b2be9f1997b195808cf067e02e811))


### Dependencies

* require nthlayer-common 5.3.1 (opensrm-dww5) ([c0fd415](https://github.com/rsionnach/nthlayer-core/commit/c0fd415436f29c671454787d0525c8398878f3d0))


### Documentation

* **deploying:** reinstall nthlayer-generate after upgrading from core 3.x (opensrm-dww5) ([5053adc](https://github.com/rsionnach/nthlayer-core/commit/5053adc6c1a8488ad9a7a00e8a53be7a8bb6af1c))

## [3.0.2](https://github.com/rsionnach/nthlayer-core/compare/v3.0.1...v3.0.2) (2026-10-23)


### Dependencies

* require nthlayer-common 5.3.0 (opensrm-pnmv) ([0303506](https://github.com/rsionnach/nthlayer-core/commit/0303506d90942370baf5e41bff4efe759197302f))

## [3.0.1](https://github.com/rsionnach/nthlayer-core/compare/v3.0.0...v3.0.1) (2026-10-21)


### Dependencies

* require nthlayer-common 5.2.0 (opensrm-g35i) ([5ce06bc](https://github.com/rsionnach/nthlayer-core/commit/5ce06bc74aaa4452403389ffce1f623d26c8abcb))

## [3.0.0](https://github.com/rsionnach/nthlayer-core/compare/v2.0.0...v3.0.0) (2026-10-12)


### ⚠ BREAKING CHANGES

* **api:** the shape of each GET /manifests `judgment_thresholds` item changes. Old (2.x): {type, bounds, measurement} with `measurement` always present (empty for audit_backlog/feedback_latency) and holding segment_dimension, segment_values and probe. New (3.0): the flat v2 entry -- segments {type, metric, measurement: {window, source?, confidence_threshold?}, outcome_signal?, segment_dimension, segment_values, bounds}; stability {type, probe, bounds}; calibration {type, measurement: {bins, window}, bounds}; audit_backlog and feedback_latency {type, bounds} with no `measurement`. segment_dimension/segment_values/probe move from `measurement` to entry level; `metric` and `outcome_signal` are new. Manifests that nthlayer-common 5.0 rejects (e.g. a 4.x-era segments threshold with no `metric`) are skipped at load with a `catalogue_load_failed` log line and drop out of /manifests: check the log after upgrading. See nthlayer-common docs/upgrading-5.0.md.

### Features

* **api:** serve judgment_thresholds as v2 entries via nthlayer-common 5.0 ([8821511](https://github.com/rsionnach/nthlayer-core/commit/8821511ed1cd3559d5c62088dafdf75e209063d1))
* **catalogue:** skip a manifest the threshold emitter rejects at load ([19f2a75](https://github.com/rsionnach/nthlayer-core/commit/19f2a7547284d49839505be41e5461ae98336a91))


### Documentation

* **api:** note the 3.0 judgment_thresholds item change and served window ([5e9ffdd](https://github.com/rsionnach/nthlayer-core/commit/5e9ffdd89d1e86e4c698b4d36e4d6c905600f00d))
* **catalogue:** say what a new common threshold field still needs in core ([134eb2b](https://github.com/rsionnach/nthlayer-core/commit/134eb2bd34855ae0dd9b6dfd176f75b54f889a5c))

## [2.0.0](https://github.com/rsionnach/nthlayer-core/compare/v1.8.2...v2.0.0) (2026-10-11)


### ⚠ BREAKING CHANGES

* **api:** GET /manifests no longer lists segments, stability or calibration under `slos`; read them from the new top-level `judgment_thresholds` list ([{type, bounds, measurement}]). Clients that evaluated these from `slos` (e.g. nthlayer-workers measure) must switch.

### Features

* **api:** move judgment error magnitudes out of slos into judgment_thresholds ([d3e487a](https://github.com/rsionnach/nthlayer-core/commit/d3e487ac22ca762a01e2bfc19d77633bab1bde90))
* **api:** serialise judgment_thresholds on /manifests ([bc9d0a3](https://github.com/rsionnach/nthlayer-core/commit/bc9d0a3999a138972ccb21b2dddb40d3bccaef7a))


### Documentation

* **api:** declare judgment_thresholds in the Manifest schema ([718e935](https://github.com/rsionnach/nthlayer-core/commit/718e93532982dbd4f81fd0f5a4e7d378cddbf827))

## [1.8.2](https://github.com/rsionnach/nthlayer-core/compare/v1.8.1...v1.8.2) (2026-10-06)


### Bug Fixes

* **deps:** declare compatibility with nthlayer-common 3.0.0 ([bd8b870](https://github.com/rsionnach/nthlayer-core/commit/bd8b87002b97daed8de772ac2b20ed7e1a8eb17e))
* **deps:** declare compatibility with nthlayer-common 3.0.0 ([0c804a8](https://github.com/rsionnach/nthlayer-core/commit/0c804a84699a6eb7fff5d0e71f4a24cb3975b259))

## [1.8.1](https://github.com/rsionnach/nthlayer-core/compare/v1.8.0...v1.8.1) (2026-09-27)


### Bug Fixes

* declare the nthlayer-common range this repo is actually tested against ([4604c59](https://github.com/rsionnach/nthlayer-core/commit/4604c59213e37e70a3f68f0ef90bf6b865141366))
* declare the nthlayer-common range this repo is actually tested against (opensrm-p3bm) ([18f68c8](https://github.com/rsionnach/nthlayer-core/commit/18f68c8e9e44842eead9b0de652c8514ad0dc2b5))


### Documentation

* add contributing guide (opensrm-tu04.4) ([6b43a51](https://github.com/rsionnach/nthlayer-core/commit/6b43a51aa827cf3292cb535f9119986fd0df0794))
* record why the dependency guards are copied, not shared ([8debf06](https://github.com/rsionnach/nthlayer-core/commit/8debf06687a56e2a78d144863cab57b83e8a925e))
* **tests:** attribute the silent-skip precedent to the repos it happened in ([2286d8e](https://github.com/rsionnach/nthlayer-core/commit/2286d8ed951cb7eab1f18dec699a658d9ea34843))
* **tests:** attribute the silent-skip precedent to the repos it happened in ([e3f16eb](https://github.com/rsionnach/nthlayer-core/commit/e3f16ebc4ce1285709a9ac5d0bb7421a0f46bf63))
* **tests:** name where the floor guard's red actually surfaces ([1487284](https://github.com/rsionnach/nthlayer-core/commit/148728472df0e0961caf2ce133fdeb4788dbcf5d))

## [1.8.0](https://github.com/rsionnach/nthlayer-core/compare/v1.7.0...v1.8.0) (2026-06-19)


### Features

* **tu04.2.1:** drift gate for deploying.md against source ([3d9e3eb](https://github.com/rsionnach/nthlayer-core/commit/3d9e3eb469129348446e05d704fa63d4e4e350d1))


### Documentation

* **tu04.2:** drop X.Y.Z placeholder; nthlayer --version now reports correctly ([2752532](https://github.com/rsionnach/nthlayer-core/commit/27525324ccb8a2c48e27828a0e40c92fce464cc0))

## [1.7.0](https://github.com/rsionnach/nthlayer-core/compare/v1.6.0...v1.7.0) (2026-06-17)


### Features

* **api:** add POST /verdicts/{id}/override handler · opensrm-jmy.18 ([367bc3d](https://github.com/rsionnach/nthlayer-core/commit/367bc3d73ebcf11aebc118ccb020147b68726a8b))
* **store:** implement VerdictStore ABC on Store · opensrm-jmy.18 ([1638d67](https://github.com/rsionnach/nthlayer-core/commit/1638d673ac852427a843007d15ee65ac46bf00ce))
* **tu04.1.1:** OpenAPI 3.1 framework + /health worked example ([8002a4e](https://github.com/rsionnach/nthlayer-core/commit/8002a4e28820f6adb2629100be5c78bbea095fa1))
* **tu04.1.1:** scripts/regen_openapi.py + initial openapi.json ([850a6e1](https://github.com/rsionnach/nthlayer-core/commit/850a6e1a33b161170487fc4a8073d8e0fc20f158))
* **tu04.1.1:** serve OpenAPI spec at GET /openapi.json ([bbe6418](https://github.com/rsionnach/nthlayer-core/commit/bbe641870c66e88e2399ca72396eb280e57d9bc5))
* **tu04.1.2.2:** cap GET limit at 1000 to bound DoS surface ([83dacf8](https://github.com/rsionnach/nthlayer-core/commit/83dacf832cc2229d83d757e67cc105dfa1111bee))
* **tu04.1.2:** document /verdicts* path group (7 routes) ([f966fa6](https://github.com/rsionnach/nthlayer-core/commit/f966fa6725b2a22004667929389efaf52539ff03))
* **tu04.1.3:** document /assessments and /cases path groups (8 routes) ([d60505a](https://github.com/rsionnach/nthlayer-core/commit/d60505a477f39050b607449fa262b0ee1940e337))
* **tu04.1.4:** document remainder path groups (13 routes) + close parity gap ([ec8f049](https://github.com/rsionnach/nthlayer-core/commit/ec8f0494c5ef6ab8e849e7aa39080dee0cd54870))


### Bug Fixes

* **ci:** add ruff to dev deps (5vuz miss) ([145ca59](https://github.com/rsionnach/nthlayer-core/commit/145ca59cb4563eb7d5dea67fe8d156220a1a9c2e))
* **ci:** add sibling-checkout pattern for nthlayer-common (5vuz miss) ([4f85c76](https://github.com/rsionnach/nthlayer-core/commit/4f85c7692d0a34b96b7ddedcddee654a61a68af2))
* **ci:** add tag-push + workflow_dispatch triggers to release.yml ([eb1b85a](https://github.com/rsionnach/nthlayer-core/commit/eb1b85af5b067dbc60afd9ec173bbc9ad4d1d859))


### Code Refactoring

* read version from importlib.metadata, not source literal ([9337df2](https://github.com/rsionnach/nthlayer-core/commit/9337df221d71abd0fb18de1c1e2d5896a8b58b84))


### Documentation

* **CLAUDE.md:** catch up auto-memory drift from prior bead sessions ([6945bac](https://github.com/rsionnach/nthlayer-core/commit/6945bace66b617fd21162dfe97bf501e52942cc3))
* **CLAUDE.md:** document release-please + smoke gate + Dependabot ([0f7433f](https://github.com/rsionnach/nthlayer-core/commit/0f7433f0a9de568932a8b25f1c2edd1c9e54bbf2))
* link to ecosystem testing conventions (opensrm-2wkc) ([271ddb1](https://github.com/rsionnach/nthlayer-core/commit/271ddb1a2cf3edaf73da0befe264839b9a1debb5))
* thin CLAUDE.md; move detail to AGENTS.md + docs/ ([f7fb4ca](https://github.com/rsionnach/nthlayer-core/commit/f7fb4cad547fc94529379a525b1983a44434adac))
* **tu04.1.2.1:** hard rule [#4](https://github.com/rsionnach/nthlayer-core/issues/4) record_invalid → verdict_invalid ([d2392d1](https://github.com/rsionnach/nthlayer-core/commit/d2392d19da66c66f7f9f0314aa7a4bbf4511d1a9))
* **tu04.1.4.1:** document threshold=0 semantics on /heartbeats and /monitoring ([11570c0](https://github.com/rsionnach/nthlayer-core/commit/11570c00f36dac556619dc79c217d34e726a85ad))
* **tu04.1.4.2:** clarify change-freeze name uniqueness scope ([146da2a](https://github.com/rsionnach/nthlayer-core/commit/146da2ad8321684c068d6c78df8d3e19f1003c29))
* **tu04.1.5:** OpenAPI pointer in CLAUDE.md + regen discipline in AGENTS.md ([d44dd6f](https://github.com/rsionnach/nthlayer-core/commit/d44dd6f639fbd6ac42d25efa2e67033e626fd3eb))
* **tu04.2:** deploying.md How-to — Litestream sidecar (documented, not validated) ([7d0dfbc](https://github.com/rsionnach/nthlayer-core/commit/7d0dfbc9c9c8323bb5dc81ebc545708fae245797))
* **tu04.2:** deploying.md Reference — 7-row troubleshooting table + expansions ([1a4b8fa](https://github.com/rsionnach/nthlayer-core/commit/1a4b8fab54149a19689c32a3fa5ffb24060ae1ca))
* **tu04.2:** deploying.md Reference — CLI + env vars + manifests directory ([fcfdf6a](https://github.com/rsionnach/nthlayer-core/commit/fcfdf6a96071cadb8eea4d19a48b262f104252e6))
* **tu04.2:** deploying.md skeleton + Tutorial section (validated in tmpdir) ([8c7e666](https://github.com/rsionnach/nthlayer-core/commit/8c7e666f530108332456010dcc8604ae2f510a09))
* **tu04.2:** README Configuration section links to canonical deploying.md ([61e5499](https://github.com/rsionnach/nthlayer-core/commit/61e5499820e27f05c2b2e26e7c0083ca9a59ea2c))
* **tu04.2:** troubleshooting prose-review fixes (cross-platform errno, durable path, log handle) ([b7cedb2](https://github.com/rsionnach/nthlayer-core/commit/b7cedb29d67012b4848b4ed3d24fdf06f488e369))
* **tu04.2:** Tutorial prose-review fixes (version placeholder, cd handoff, voice tightening) ([e2df256](https://github.com/rsionnach/nthlayer-core/commit/e2df256c8fcbbd69789232effd13e38792b235bb))
* **tu04.2:** Tutorial spec-review fixes — host-consistency note + 409 paragraph cut ([277d286](https://github.com/rsionnach/nthlayer-core/commit/277d286d53566417eb53d8f7059a7e3a609b2323))

## [1.6.0](https://github.com/rsionnach/nthlayer-core/compare/v1.5.0...v1.6.0) (2026-05-10)


### Features

* **server:** CloudEvents envelope auto-detect on POST /verdicts + /assessments ([9bace14](https://github.com/rsionnach/nthlayer-core/commit/9bace144f6ba292f90bdc7ef9186b6de73e506a1))


### Bug Fixes

* **core:** suppress raw exception strings in 500 responses ([76466fc](https://github.com/rsionnach/nthlayer-core/commit/76466fc514842c175fd09c1860e56e6fb1993ecf))


### Code Refactoring

* align package name + import path symmetrically (nthlayer-core) ([4cc19fc](https://github.com/rsionnach/nthlayer-core/commit/4cc19fc6353ff3c3512e7350264e0446243ee240))


### Documentation

* add README — Tier 1 HTTP API server overview ([29c351c](https://github.com/rsionnach/nthlayer-core/commit/29c351cc085f45506f8dcef7ffa1dc30a047386a))
* **CLAUDE.md:** document _store_error_response opacity helper ([32425e4](https://github.com/rsionnach/nthlayer-core/commit/32425e4997b6f32431266c220a6fee7f71cc5a0e))
* **comments:** inline pointer to envelope auto-detect decision ([ecfe749](https://github.com/rsionnach/nthlayer-core/commit/ecfe749ed57f48e8a3e94d37171c2503b05465e4))

## v1.5.0 — 2026-05-03

First lockstep release with the rest of the v1.5 ecosystem. Major change:

**CloudEvents envelope auto-detect on POST /verdicts and /assessments**
(opensrm-saun.1.2). Both endpoints now detect a CloudEvents v1.0 envelope
by the presence of a top-level `specversion` field and unwrap the inner
`data` payload before validation. Raw record submissions continue to work
(back-compat for tests and pre-saun.1.2 callers). v2 will deprecate the
raw path and require the envelope. New error contract:
- `400 envelope_invalid` — envelope-level error (missing required
  CloudEvents attribute, wrong specversion, non-dict data).
  `envelope_version: null` so workers debugging transport issues can
  distinguish from domain errors.
- `422 verdict_invalid` / `422 assessment_invalid` — envelope unwrapped,
  inner record fails validation. `envelope_version: "1.0"` so the
  caller knows the envelope side was OK.

The bead also surfaced and resolved the cross-tier wire-format alignment
issue: workers' `to_dict(Verdict)` was emitting `verdict_type`/`timestamp`
while core's API expected `type`/`created_at`. Fix landed in
`nthlayer-common`; core's contract now matches what wrapped envelopes
deliver.

7 new tests in `tests/test_api.py::TestPostVerdictEnvelope` cover the
auto-detect contract: envelope round-trip, missing-attr 400, wrong
specversion 400, non-dict data 400, inner-record 422 with
`envelope_version: "1.0"`, and the raw-fallback path (no envelope, status
quo behaviour).

## Provenance

`nthlayer-core` is the Tier 1 (reliability-critical) process in the three-tier
NthLayer architecture decided 2026-04-21
([`docs/superpowers/specs/2026-04-21-spec-revision-summary.md`][spec-revision] in the
`opensrm` repo). It is one of the three new repositories created as part of the
six-repo consolidation
([`docs/superpowers/specs/2026-04-21-repo-consolidation-recommendation.md`][consol]).

The package name on PyPI is `nthlayer` — `pip install nthlayer` gives you the core
process (server, verdict store, case management, manifest catalogue, change-freeze
state, heartbeat tracking, retention). Workers and bench depend on this service
via HTTP API only.

## Build sequence (epic-level)

The contents of this initial commit reflect work from the **v1.5 epic plan**
([`docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md`][v15-plan]),
phases:

- **Phase 0 — pre-implementation decisions.** Auth flow, default policy posture,
  team-filtering for case routing, Regorus-vs-regopy fallback, v1.5 boundary
  decisions ratified. Decision document:
  `docs/superpowers/plans/2026-04-21-phase-0-decisions.md`.
- **Phase 1A — primitives.** Most of this work landed in `nthlayer-common`
  (CoreAPIClient, CloudEvents helpers, unified Config, v1.5 verdict types,
  error hierarchy). `nthlayer-core`'s own contribution at this phase was the
  HTTP API skeleton.
- **Phase 1B — core completeness.** Unified store schema (verdicts, assessments,
  cases, change-freezes, heartbeats, component-state, manifests, retention),
  HTTP API surface for all of them, lineage walking, retention runner,
  server lifecycle. This is the bulk of the code shipped here.
- **Phase 2 — manifest catalogue.** `apiVersion: opensrm.nthlayer.io/v2` parser,
  v1 backward-compatibility, manifest catalogue endpoints
  (`GET /manifests`, `GET /manifests/{service}`), suppression audit hooks,
  component-state persistence for worker modules.

## What is in this initial commit

**Source layout** (`src/nthlayer/`):

- `server.py` — Starlette ASGI server. Routes for verdicts, assessments,
  cases (with lease acquisition for operator handling), change-freezes,
  heartbeats, manifests, component-state, monitoring (`/monitoring/stuck-action-requests`).
  Health endpoint at `GET /health`.
- `store.py` — `StorePool` with per-table SQLite stores (WAL mode,
  thread-local connections). Atomic conditional UPDATE for verdict outcome
  resolution. Retention runner. Idempotent inserts where appropriate.
- `catalogue.py` — Manifest catalogue. Loads OpenSRM manifests from a configured
  directory, normalises into a single `Manifest` shape, exposes them via the
  manifest endpoints. Used by every worker module to look up service tier,
  SLOs, dependencies, ownership.
- `cli.py` — `nthlayer serve` entry point. Parses config, opens stores, mounts
  the ASGI app, runs uvicorn.
- `__init__.py` — Package marker; declares the public re-export surface.

**Tests** (`tests/`):

- `test_health.py`, `test_api.py`, `test_api_manifests.py`,
  `test_api_cases.py`, `test_api_heartbeats.py`,
  `test_api_component_state.py`, `test_api_suppressions.py` — endpoint
  contract tests (Starlette TestClient).
- `test_store.py`, `test_retention.py` — storage layer tests.

**Configuration:**

- `pyproject.toml` — depends on `nthlayer-common>=0.1.8`, `starlette>=0.40`,
  `uvicorn>=0.30`, `httpx>=0.27`. Console script: `nthlayer = "nthlayer.cli:main"`.
- `uv.lock` — committed for reproducible dev installs.

## Things deliberately NOT yet in this repo

- **Authorise / executor modules.** Per the v1.5 boundary decision, respond
  retains execution ownership in v1.5; `nthlayer-core` will gain authorise +
  executor modules in v2 (Regorus + Biscuit policy evaluation, IPLD-CID-anchored
  capability tokens). Tracked in
  `docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md` v2-deferred section.
- **IPLD CIDv1 verdict identity.** v1.5 uses string IDs (`vrd-...`); v2 migrates
  to canonical-CBOR-encoded CIDs.
- **Rekor anchoring.** v2 daily Merkle-root publication for tamper evidence.
- **Bytewax dataflow for correlation.** v1.5 uses asyncio session windows in the
  workers process; v2 may migrate the high-throughput path to Bytewax.

## How this repo evolves

`nthlayer-core` is API-stability-critical from v1.5 onwards: every other tier
(workers, bench) depends on its HTTP API surface. Strict semver applies. The
HTTP API is documented in OpenAPI form (planned: `docs/openapi.yaml`).

Future work attaches as normal commits with conventional commit messages.
The next major work item is the v1.5 → v2 migration, which is a separate
epic and will be developed on a feature branch.

[spec-revision]: ../opensrm/docs/superpowers/specs/2026-04-21-spec-revision-summary.md
[consol]: ../opensrm/docs/superpowers/specs/2026-04-21-repo-consolidation-recommendation.md
[v15-plan]: ../opensrm/docs/superpowers/plans/2026-04-21-nthlayer-v1.5-epic-tree.md
