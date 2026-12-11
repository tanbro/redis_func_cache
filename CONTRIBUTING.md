# Contributing

Thank you for your interest in contributing to redis_func_cache! This document provides guidelines and information to help you contribute effectively to the project.

## Code of Conduct

By participating in this project, you are expected to uphold our Code of Conduct, which promotes a welcoming and inclusive environment for all contributors.

## How to Contribute

### Reporting Bugs

Before reporting a bug, please check the existing issues to see if it has been reported. If not, create a new issue with:

- A clear and descriptive title
- A detailed description of the problem
- Steps to reproduce the issue
- Expected vs. actual behavior
- Your environment information (Python version, Redis version, OS, etc.)

### Suggesting Enhancements

We welcome feature requests and suggestions. To propose an enhancement:

1. Check existing issues to avoid duplicates
2. Create a new issue with a clear title and detailed description
3. Explain why this enhancement would be useful
4. If possible, provide examples of how the feature would be used

### Code Contributions

#### Development Setup

1. Fork the repository

2. Clone your fork:

   ```bash
   git clone https://github.com/your-username/redis_func_cache.git
   cd redis_func_cache
   ```

3. initialize the development environment

   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .[all] --group dev
   ```

   Or if you are using [uv][]:

   ```bash
   uv sync --all-extras --dev
   ```

   A virtual environment is created at directory `.venv`. You can activate it by running `source .venv/bin/activate` or `.venv/Scripts/activate` on Windows.

   The minimum required Python version is 3.10.

   The `dev` group installs only the test dependencies. To build the documentation locally, add the docs group: `uv sync --all-extras --dev --group docs` (ReadTheDocs does the same on its side).

   Install the [pre-commit][] hooks:

   ```bash
   pre-commit install
   ```

#### Running Tests

Ensure all tests pass before submitting changes:

```bash
uv run pytest -xv --cov
```

The tests provision their own servers via [testcontainers](https://testcontainers-python.readthedocs.io/):
each pytest process starts the selected backend family's standalone server plus a 3-node cluster
(`tests/_containers.py`) and stops them at exit — no external Redis needed, and the cluster test
groups always run. Select the client family with `FUNC_CACHE_TEST_BACKEND=redis|valkey|glide`
(default `redis`); each family runs the FULL suite against its own server — the client libraries
are never assumed isomorphic.

A Docker Compose file for multi-version matrix testing is provided in the `docker` directory. You can run it by executing:

```bash
cd docker
docker compose run --rm unittest
```

It runs the full matrix (the declared Python bounds, 3.10 and 3.15 — mirroring CI — × client family; override with `PYTHON_LIST`/`BACKEND_LIST`) via `tests/run.sh` and propagates the exit code. The runner container mounts the host Docker socket, so the testcontainers-managed servers start on the host Docker daemon and are reachable from the container (`network_mode: host`).

The test container uses `uv run --frozen`, which installs dependencies strictly from `uv.lock` and never updates it. Note that `uv.lock` is **not** tracked in SCM (`*.lock` is gitignored), so:

- On a fresh checkout without `uv.lock`, the test script generates it once automatically before running.
- If you change dependencies in `pyproject.toml`, regenerate the lock yourself, otherwise the container keeps testing against the outdated resolution:

  ```bash
  uv lock
  ```

The container mounts named volumes for the uv download cache and the per-version virtual environments (`/venvs`), so repeated runs only do incremental installs. To force a full rebuild, remove them with `docker compose down -v`.

#### Code Style

We use several tools to maintain code quality:

- **Ruff**: For linting and formatting. Check <https://docs.astral.sh/ruff/> for more details.
- **ty** (pre-commit hook) and **mypy** / **pyright** (CI static checks): for static type checking.
- **Pre-commit hooks**: To automatically check code before committing. Check <https://pre-commit.com/> for more details.

Some hooks are `language: system` and invoke external tools, so besides the Python toolchain above you also need:

- **Node.js / npx**: the `prettier` hook runs via `npx` (any recent Node LTS works; it downloads prettier on first use).
- **lua-language-server**: the `luals` hook statically checks the Lua scripts against `src/redis_func_cache/lua/.luarc.json` and the Redis type stubs in `src/redis_func_cache/lua/meta/` (both are development-only files and are excluded from the built wheel/sdist).

You should install them before making changes. The same suite runs in CI as the `static-check` job of the [quality gates workflow](https://github.com/tanbro/redis_func_cache/blob/main/.github/workflows/quality-gates.yml) (pre-commit, mypy and pyright in one job), so a commit that bypasses the local hooks will be caught there.

To run checks manually:

```bash
# Run all pre-commit checks (includes ruff, ty, luals and prettier)
pre-commit run -a

# Run lint and format
ruff check --fix
ruff format

# Run static type checking (mypy is injected on demand, not a dev dependency)
uv run --with mypy mypy
uvx pyright
```

#### Making Changes

1. Create a new branch for your feature or bugfix:

   ```bash
   git checkout -b feature/your-feature-name
   ```

2. Make your changes, following the code style guidelines

3. Add tests for new functionality

4. Ensure all tests pass — see [Running Tests](#running-tests) for the Redis setup and the Docker-based runner.

5. Commit your changes with a clear, descriptive commit message

6. Push to your fork and submit a pull request

### Pull Request Guidelines

When submitting a pull request:

1. Provide a clear title and description
2. Reference any related issues
3. Ensure your code follows the project's style guidelines
4. Include tests for new functionality
5. Update documentation as needed
6. Keep pull requests focused on a single feature or bugfix

### Documentation

Improvements to documentation are always welcome. This includes:

- Updates to README.md
- Docstring improvements
- Examples and tutorials
- Comments in code

## Development Practices

### Lua Scripts

This project uses Redis Lua scripts for atomic operations. When modifying Lua scripts:

1. Ensure scripts remain atomic and efficient
2. Test with various Redis versions
3. Keep scripts readable and well-commented
4. Follow existing patterns in the codebase

### Testing

We maintain high test coverage and follow these practices:

1. Write unit tests for new functionality
2. Test both synchronous and asynchronous code paths
3. Include edge cases and error conditions
4. Test with different cache policies
5. Use appropriate mocking when needed

### Versioning

We follow [PEP 440](https://peps.python.org/pep-0440/).

## Getting Help

If you need help with your contribution:

1. Check the documentation and existing issues
2. Join our community discussions
3. Contact the maintainers directly

## Architecture

The library is client-library-agnostic: it talks to a small **adapter contract**, and composes
three orthogonal components into a `Policy`: **Keying** (key naming), **Hasher** (per-call sub-key
computation) and **Scripts** (Lua script declarations + ARGV builders). The facade
(`RedisFuncCache`) owns the adapter built from the user's `client` (fixed-client mode) or built
per call in `factory` mode, and passes it to every policy method that talks to Redis; script
invocation state is memoized inside the adapter, so nothing outlives the client it was built
against. The module structure:

```mermaid
graph LR
    RedisFuncCache --> Policy
    RedisFuncCache --> Serializer
    RedisFuncCache -->|"owns"| Adapter
    Policy --> Keying
    Policy --> Hasher
    Policy --> Scripts
    Policy -->|"script text"| Adapter
    Keying --> SingleKeying
    Keying --> MultipleKeying
    SingleKeying --> ClusterSingleKeying
    MultipleKeying --> ClusterMultipleKeying
    Scripts --> FifoScripts
    Scripts --> FifoTScripts
    Scripts --> LfuScripts
    Scripts --> HyperbolicScripts
    Scripts --> GdsfScripts
    Scripts --> LruScripts
    Scripts --> LruTScripts
    Scripts --> LruTrScripts
    Scripts --> MruScripts
    Scripts --> RrScripts
    Serializer --> json
    Serializer --> pickle
    Serializer --> dill
    Serializer --> msgpack
    Serializer --> bson
    Serializer --> yaml
    Serializer --> cbor
    Serializer --> cloudpickle
```

The adapter seam — the only place a client library is named. Each family module provides
`matches` (family detection) and `create_adapter` (nature-matching construction); the package-level
`create_adapter` dispatches across the installed families. Scripts subclasses pick the Lua files:

```mermaid
graph
    subgraph adapters
        create_adapter --> RedisAdapter
        create_adapter --> AsyncRedisAdapter
        create_adapter --> ValkeyAdapter
        create_adapter --> AsyncValkeyAdapter
        create_adapter --> GlideAdapter
        create_adapter --> AsyncGlideAdapter
    end
    RedisAdapter -->|"register_script · evalsha"| redispy["redis-py"]
    AsyncRedisAdapter --> redispy
    ValkeyAdapter --> valkeypy["valkey-py"]
    AsyncValkeyAdapter --> valkeypy
    GlideAdapter --> glide["valkey-glide<br/>(glide + glide_sync)"]
    AsyncGlideAdapter --> glide
    subgraph lua["src/redis_func_cache/lua"]
        lru_get_lua["lru_get.lua"]
        lru_put_lua["lru_put.lua"]
        lru_t_get_lua["lru_t_get.lua"]
        lru_tr_put_lua["lru_tr_put.lua"]
        fifo_get_lua["fifo_get.lua"]
        fifo_put_lua["fifo_put.lua"]
        fifo_t_put_lua["fifo_t_put.lua"]
        lfu_get_lua["lfu_get.lua"]
        lfu_put_lua["lfu_put.lua"]
        hyperbolic_get_lua["hyperbolic_get.lua"]
        hyperbolic_put_lua["hyperbolic_put.lua"]
        gdsf_get_lua["gdsf_get.lua"]
        gdsf_put_lua["gdsf_put.lua"]
        rr_get_lua["rr_get.lua"]
        rr_put_lua["rr_put.lua"]
        vacuum_lua["vacuum.lua"]
    end
    Scripts -->|"read_get_put_scripts / read_vacuum_script"| lua
```

Core classes (`client` is the user-supplied client instance; the facade resolves it into the
adapter once per nature and owns it):

```mermaid
classDiagram
    class RedisFuncCache {
        -_client_instance: ClientT | None
        -_client_factory: Callable | None
        -_sync_adapter: SyncAdapter | None
        -_async_adapter: AsyncAdapter | None
        -_policy: Policy
        +__init__(name, policy, client, factory)
        +get_client() -> ClientT
        +__call__(func)
        +decorate(func)
        +exec(user_function, user_args, user_kwds)
        +aexec(user_function, user_args, user_kwds)
        -_create_sync_adapter(client) -> SyncAdapter
        -_create_async_adapter(client) -> AsyncAdapter
    }

    class Policy {
        <<stateless, shareable preset>>
        +keying: Keying
        +hasher: Hasher
        +scripts: Scripts
        +locate(prefix, name, f, args, kwds) -> Tuple~keys, hash~
        +calc_key_pair(prefix, name, f, args, kwds) -> Tuple~str, str~
        +calc_hash(f, args, kwds) -> HashValue
        +get(adapter, prefix, name, f, args, kwds) -> Encoded | None
        +put(adapter, prefix, name, f, args, kwds, value, maxsize) -> None
        +purge_all_pairs(adapter, prefix, name) -> int
        +purge_one_pair(adapter, index_key, value_key) -> int
        +vacuum_all_pairs(adapter, prefix, name) -> int
        +get_size(adapter, prefix, name) -> int
    }

    class Adapter {
        <<contract, per family and nature>>
        +is_async: Literal[True, False]
        +run_script(script, keys, args) -> Any
        +scan_iter(match) -> Iterator[KeyName]
        +delete(keys) -> int
        +unlink(keys) -> int
        +scard(key) -> int
        +zcard(key) -> int
    }

    class Scripts {
        <<pure declaration>>
        get_script: str
        put_script: str
        +index_structure: str
        +read_get_put_scripts() -> Tuple
        +read_vacuum_script() -> str
        +calc_ext_args(f, args, kwds, options) -> Iterable | None
    }

    RedisFuncCache --> Policy : uses
    RedisFuncCache --> Adapter : owns
    Policy --> Adapter : per-call argument
    Policy --> Keying
    Policy --> Hasher
    Policy --> Scripts
    Policy --> Adapter : run_script(script text)
```

Composition of the three orthogonal dimensions (keying / hasher / scripts):

```mermaid
classDiagram
    class lru_policy {
        Policy preset
    }

    class sk_lru {
        <<SingleKeying>>
        key = "lru"
    }

    class LruScripts {
        get_script = "lru_get.lua"
        put_script = "lru_put.lua"
    }

    class PickleMd5Hasher {
        __hash_config__ = ...
    }

    lru_policy --> sk_lru
    lru_policy --> LruScripts
    lru_policy --> PickleMd5Hasher

    class fifo_policy {
        Policy preset
    }

    class sk_fifo {
        <<SingleKeying>>
        key = "fifo"
    }

    class FifoScripts {
        get_script = "fifo_get.lua"
        put_script = "fifo_put.lua"
    }

    fifo_policy --> sk_fifo
    fifo_policy --> FifoScripts
    fifo_policy --> PickleMd5Hasher
```

The four built-in keying variants:

```mermaid
classDiagram
    class Keying {
        <<abstract>>
        key: str
    }

    class SingleKeying
    class MultipleKeying
    class ClusterSingleKeying
    class ClusterMultipleKeying

    Keying <|-- SingleKeying
    Keying <|-- MultipleKeying
    SingleKeying <|-- ClusterSingleKeying
    MultipleKeying <|-- ClusterMultipleKeying
```

Decorator and proxy:

```mermaid
classDiagram
    class RedisFuncCache {
        +__call__(user_function) -> CallableT
        +decorate(user_function) -> CallableT
    }

    class Wrapper {
        <<nested closure of decorate>>
        +wrapper(*user_args, **user_kwargs)
        +awrapper(*user_args, **user_kwargs)
    }

    RedisFuncCache --> Wrapper
```

## License

By contributing to redis_func_cache, you agree that your contributions will be licensed under what described in the `LICENSE.md` file.

[uv]: https://docs.astral.sh/uv/ "An extremely fast Python package and project manager, written in Rust."
[pre-commit]: https://pre-commit.com/ "A framework for managing and maintaining multi-language pre-commit hooks."
