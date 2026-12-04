# OrgService — Pendentes do scan de código

**Atualizado:** 2026-12-02 · **Branch:** `dev` (com trabalho em curso de outra sessão: `apps/documents/`, `apps/offerings/functions/`, `services/`)

Os itens já corrigidos (S1, S2, S4, S5, S6, P1, D1 e parte de C1) foram retirados. S3 (`people.view` para todos os utilizadores com sessão) é intencional.

Legenda: ✅ verificado a correr código · 📖 lido no código

---

## 1. Ações manuais (antes do próximo deploy)

| Ação | Porquê |
|---|---|
| No `.env` do servidor, definir `ENVIRONMENT=prod` | Sem isto, o deploy (que agora usa `docker-compose.yml`) arranca o `runserver` com as definições de desenvolvimento |
| Localmente, correr `docker compose up -d db` | Recria o contentor para o Postgres ficar só em `127.0.0.1`. Os dados ficam no volume `pgdata` |

---

## 2. Resultado dos passos do CI (corridos localmente)

Os mesmos passos de `.github/workflows/ci.yml`, sobre a árvore de trabalho atual (incluindo o trabalho não commitado da outra sessão).

| Passo do CI | Resultado | Detalhe |
|---|---|---|
| `uv sync --locked` | ✅ passa | `uv lock --check` e `uv sync --locked --dry-run`: lockfile coerente com o `pyproject.toml`, nada a mudar. Não corri o sync a sério para não mexer no `.venv` partilhado |
| `ruff check .` | ✅ passa | |
| `ruff format --check .` | ❌ **falha** | **74 ficheiros**: 68 novos e 6 alterados, todos do trabalho em curso. `services/file_reader_service` 23, `services/ocr_service` 15, `services/file_writer_service` 8, `apps/offerings` 10, `apps/requests` 6, `apps/resources` 4, `apps/documents` 4, `tests` 4. Corrigir com `ruff format .` quando esse trabalho estiver pronto |
| `pip-audit` | ✅ passa | Nenhuma vulnerabilidade conhecida. Ignorados (não estão no PyPI): `orgplatform`, `file-reader-service`, `file-writer-service`, os pacotes locais |
| `pytest` | ✅ passa | **598 passed**, 0 falhas, em 5 min 34 s (Postgres 16, `ENVIRONMENT=test`). 1 aviso: `tests/test_execution_runtime.py::test_task_table_navigation_…` cria um `datetime` sem fuso horário (`2099-01-01`). Usar `timezone.make_aware(...)`. **Atenção:** o `pytest.ini` tem agora `testpaths = tests`, por isso os testes de `services/*/tests/` **não correm no CI** (antes falhavam 4). Acrescentar um passo próprio ao CI ou incluí-los no `testpaths` |

**Conclusão:** o CI ficaria **vermelho** só por causa do `ruff format` do trabalho em curso. Testes, lint, lockfile e auditoria de dependências estão bem. O teste instável do `test_seed.py` não voltou a falhar.

---

## 3. Estrutura e complexidade (análise detalhada)

Ficou adiado porque estes ficheiros estão a ser alterados por outra sessão. Fazer depois de esse trabalho ser commitado.

### 3.2 `task_action` (`apps/offerings/execution.py`) ✅ feito (2026-12-03)

**Antes:** F (91), um `if/elif` de ~230 linhas com 11 ações; as permissões em três sítios e a tarefa lida duas vezes.

**Agora:**
- Uma tabela `ACTIONS` com uma regra por ação: quem (`_managers`, `_executors`, `_pausers`, `_resumers`), se é permitida com a execução à espera (`when_waiting`) ou num passo automático (`on_function_step`), e a função que a executa (`_do_pause`, `_do_edit_pause`, `_do_resume`, `_do_assign`, `_do_claim`, `_do_start`, `_do_complete`, `_do_fail`, `_do_retry`, `_do_branch`).
- `task_action` C (18): carrega e bloqueia (a primeira leitura é só `values_list("execution_id")`), faz as verificações comuns pela mesma ordem e chama a regra. Nenhuma função nova passa de C; a maior é `_do_edit_pause` C (13).
- Partilhados: `_validate_pause` (motivo e data agendada, usado por pausar e editar pausa), `_cancel_pause_appointment`, `_check_finishable` (concluir/falhar) e `_decide` (repetir/seguir o ramo de erro).
- A pausa com data agendada (`scheduled_for`, `parse_scheduled_for`, `_pause_appointment`) e a edição de pausas mantêm-se iguais.

**Verificação:** teste de caracterização novo, `tests/test_task_action_matrix.py`: 16 variantes de ação × 6 estados × 4 pessoas = 384 casos, gravados com o código antigo em `tests/fixtures/task_action_matrix.json`; o código novo dá exatamente o mesmo resultado em todos. Suite completa: 725 testes passam. A tabela de permissões em «Service Offerings» (Obsidian) foi atualizada (estava desatualizada: dizia que só o atribuído concluía).

### 3.3 `parse_definition` (`apps/offerings/builder.py`) ✅ feito (2026-12-03)

**Antes:** F (49), um ciclo de ~100 linhas, sem limites de tamanho.

**Agora:**
- `parse_definition` C (11): lê o JSON, aplica os limites e junta os passos. Cada passo é validado por `_parse_step` (C 11), com uma função por campo: `_pick_offering`, `_pick_role`, `_parse_sla`, `_parse_inputs`, `_parse_function` (todas A/B). As referências `next` / `on_error` são resolvidas em `_resolve_references` (C 12). O contexto (papéis, ofertas, serviço) vai num `_ParseContext`.
- **Limites:** `MAX_STEPS = 200` passos, `MAX_INPUTS_PER_STEP = 50` (os excedentes são cortados e o passo mostra o erro), `MAX_DEFINITION_BYTES = 1 MB` (recusado antes de ler o JSON) e, em `request_form.py`, `MAX_FORM_QUESTIONS = 100` perguntas por formulário, que vale para o formulário do pedido e para o de cada passo «Preencher formulário».
- `errors` passou a ser só o resultado dos problemas gerais (JSON ilegível, plano demasiado grande); os erros por passo continuam em `step_errors`.

**Verificação:** a versão antiga e a nova foram comparadas em 2056 casos (os planos de todas as ofertas da base de desenvolvimento e 1000 planos aleatórios com valores inválidos, com e sem restrição de papéis por serviço): 0 diferenças abaixo dos limites. As restantes funções de `builder.py` (incluindo as do diagrama: `parse_position`, `parse_layout`, `layout_from_offering`) não mudaram. Testes novos em `tests/test_builder_limits.py`; 172 testes do editor, dos passos e dos formulários passam.

### 3.4 `read_version` (`apps/requests/reading.py`): E (37), código novo 📖

**Reanalisado 2026-12-02:** igual. O OCR continua a correr com a tarefa e a execução bloqueadas (cerca de 2 s numa certidão real).

**O que faz:** lê um ficheiro do storage, inspeciona-o, corre o OCR e a extração de campos (com fallback para só OCR), calcula a confiança, verifica se o tipo de documento bate certo e grava a leitura.

**Problemas:**
- **Seis responsabilidades numa função:** I/O, inspeção, extração com dois níveis de `try/except ExtractorUnavailable`, cálculo da confiança, reconhecimento do tipo e persistência.
- **O OCR corre com locks na base de dados:** `read_version` é chamada pela função de passo `extract_document_data`, que corre dentro de `run_function_task` (`execution.py`, `@transaction.atomic` com `select_for_update` sobre a tarefa **e a execução**). O OCR (RapidOCR, no próprio processo) pode demorar segundos. Durante esse tempo, qualquer ação de um utilizador sobre essa execução fica bloqueada à espera do lock. O dispatch em si está bem (`transaction.on_commit` e Celery).
- O ficheiro inteiro é lido para memória (`handle.read()`). Está limitado por `REQUEST_ATTACHMENT_MAX_BYTES` (10 MB), por isso é aceitável.
- Ainda não está formatado (conta para a falha do `ruff format`).

**Proposta:**
1. Em `run_function_task`: ler e validar com lock, **libertar o lock** enquanto `function.run(task)` corre, e voltar a pegar no lock só para gravar o resultado, verificando de novo que a tarefa ainda é a atual (o código já é idempotente).
2. Partir `read_version` em `_read_bytes`, `_extract(client, data, doc_type, wants_fields, block)` → `(extracted, error, status)`, `_ocr_confidence(reading)` e `_check_document_type(inspection, doc_type)`.

**Risco:** médio no ponto 1 (concorrência). Baixo no ponto 2.

### 3.5 `seed_default_data.py`: 1977 linhas 📖

Já perdeu 263 linhas de código morto. Os métodos maiores são `_seed_offerings` (~400 linhas), `_seed_people` (~180) e `_seed_wf_executions` (~105). São sobretudo dados (listas de serviços, pessoas, passos) misturados com lógica de criação.

**Proposta:** passar os dados para `apps/common/demo_data/` (um módulo por domínio, com listas e dicionários simples) e deixar no comando só a lógica de criação. Já existe o precedente `apps/common/demo_parish.py`.

**Risco:** baixo. `tests/test_seed.py` verifica o resultado.

### 3.6 `seed_cemetery_productivity.py`: `handle` F (52), `reduce_legacy` E (34) 📖

**Não é um comando pontual:** está documentado no `README.md:102` e tem testes (`tests/test_seed.py`). O comando principal deve ficar.

**Mas** a opção `--reduce-legacy` ("remove 76 of the original 100 marked demo requests") é uma migração de dados que só faz sentido uma vez, para bases antigas. Se já foi aplicada onde importa, pode sair: menos ~100 linhas e o `E (34)` desaparece. `handle` pode partir-se em `_create_request(index)` e `_create_execution(request)`.

### 3.7 `apply_column_filters` (`apps/common/tables/views.py:140`): D (29) 📖

Um ciclo sobre as colunas com `if kind == TEXT / CHOICE / DATERANGE / SUBTREE`, mais regras especiais (`pseudo_active` para `status`, organização de contexto).

**Proposta:** um método por tipo (`_filter_text`, `_filter_choice`, `_filter_daterange`, `_filter_subtree`) num dicionário por `FilterKind`. É uma mudança mecânica. Prioridade baixa: a função está estável e bem testada (`test_table_pagination.py`, `test_dashboard_filters.py`).

### 3.8 Permissões em dois módulos 📖

`apps/common/mixins.py` tem `user_has_permission_code`, `user_has_scoped_permission`, `visible_services`, `visible_orgs` e escolhas de filtros, além dos mixins de views. `apps/common/authorization.py` tem `authorization_scope_q`, `visible_to`, `can` e os helpers de âmbito.

**O ponto mais importante:** há **duas implementações independentes** de "o utilizador tem esta permissão?":
- `_has_permission_code` (`mixins.py`), uma query a `RolePermission` com filtros próprios;
- `authorization_scope_q` (`authorization.py`), que carrega as memberships e as permissões por papel.

Os filtros de ativo/apagado (membership, pessoa, papel, organização) estão **copiados** nos dois sítios, e o tratamento dos `GrantScope` é diferente: `_has_permission_code` só pergunta "há algum scope ativo?", enquanto `authorization_scope_q` aplica o tipo de scope e o `ServiceAccess`. Hoje dão a mesma resposta para "tem a permissão nalgum lado?", mas uma mudança às regras tem de ser feita nos dois lados, ou passam a divergir.

**Feito em parte (2026-11-30):** `_has_permission_code` já usa as memberships e as permissões por papel de `authorization.py`, por isso deixou de haver duas implementações. Falta mover os restantes helpers.

**Proposta:** `authorization.py` como sítio único da lógica de permissões. `user_has_permission_code` passa a usar o mesmo carregamento de memberships e permissões (que já está em cache por pedido), e `mixins.py` fica só com os mixins de views. Mover aos poucos, mantendo reexports em `mixins.py` para não partir os imports.

---

## 4. Outros pendentes (análise detalhada)

### 4.1 Queries restantes ✅ resolvido

| Página (utilizador `p.lopes`, 3 memberships) | Início | Com a cache por permissão | **Agora** |
|---|---|---|---|
| Dashboard | 151 | 92 | **38** |
| Lista de tarefas | 282 | 68 | **31** |
| Pedidos | 69 | 48 | **26** |
| Serviços | 40 | 37 | **24** |
| Ofertas | 62 | 46 | **26** |

Com um superutilizador: 8 a 22 queries por página.

**O que mudou:**
1. `_role_permissions_for_membership` carrega todas as permissões de um papel uma vez por pedido e filtra o código em Python. Antes recarregava o papel por cada código consultado (48 queries no dashboard).
2. `_active_memberships(user)`: as memberships ativas do utilizador são lidas uma vez por pedido e usadas por `authorization_scope_q` e por `has_platform_scope`.
3. `_has_permission_code` deixou de ter query própria e responde a partir desses mesmos dados em cache.
4. `actionable_tasks`: o filtro (3 queries) é montado uma vez por pedido, mas cada chamada continua a devolver um queryset novo.
5. Lista de pedidos: `select_related("service__organization")` acabou com o N+1 da coluna Organização.
6. O helper de memo é agora público: `apps.common.permission_cache.request_memo`.

**Proteção contra regressões:** `tests/test_query_budget.py` falha se alguma destas 7 páginas passar o limite definido (valor medido + ~30%, para `p.lopes` e para o superutilizador).

**O que sobra (normal):** sessão, utilizador e perfil (3 queries por pedido, em `profiles/middleware.py`), as queries de contagem e de dados da própria página e uma query de âmbito por organização ou serviço. Não há mais N+1 nem repetições conhecidas.

#### Porque existem as que sobram (dashboard 38 / tarefas 31) ✅ medido

| Grupo | Dashboard | Tarefas | Origem |
|---|---|---|---|
| Sessão, utilizador, perfil | 3 | 3 | Mínimo de qualquer pedido com login |
| Dados de permissões | 13 | 13 | 3 memberships com 3 papéis: por papel, permissões + `grant_scopes` + `ServiceAccess` + tradução serviço→organização (`SPECIFIC_SERVICE`, `authorization.py:240`) |
| Menu do topo (`user_context`) | 5 | 5 | Corre em todas as páginas. Relê as memberships sem a cache, recalcula `visible_to` e lê os antepassados com **uma query por organização** (`context_processors.py:145`) |
| Notificações | 1 | 1 | Contador do sino |
| Conteúdo | 16 | 9 | Dashboard: 13 `COUNT` (3 sobre `requests`, 2 sobre `services`) e 3 listas. Tarefas: contagem, filtros e linhas |

**Tempo:** dashboard 80 ms (BD **28 ms**, Python/templates 52 ms), tarefas 185 ms (BD **53 ms**, Python/templates 131 ms). O número de queries já não é o gargalo. O risco com escala são as 4 queries da lista de tarefas com **10 a 12 mil caracteres de SQL** (8 a 9 ms cada já com poucos dados): o `Q` de âmbito, com subqueries aninhadas, é repetido por inteiro em cada uma.

#### Próximas otimizações, por valor e risco

| # | Otimização | Efeito | Risco |
|---|---|---|---|
| 1 | Carregar permissões em lote (`role_id__in`, `ServiceAccess` e `SPECIFIC_SERVICE` de uma vez) | 13 → ~4. Deixa de crescer com o número de memberships | Baixo |
| 2 | O menu do topo usar `_active_memberships` e ler os antepassados numa só query (ltree) | 5 → ~2, **em todas as páginas** | Baixo |
| 3 | Materializar o âmbito em listas de ids por pedido e filtrar com `IN (…)` | SQL de 10 a 12k caracteres → centenas. Maior ganho quando os dados crescerem | Médio |
| 4 | Agrupar as contagens do dashboard com `Count(..., filter=Q(...))` | 13 → ~8 | Baixo |
| 5 | Cache das permissões entre pedidos (Redis, versão invalidada por signals) | 13 → 0 na maioria dos pedidos | **Alto**: uma invalidação esquecida deixa acesso a quem já não devia ter. Só com números de produção que o justifiquem |

**Recomendado:** 1, 2 e 3. Para os 52 a 131 ms de Python/templates, o passo seguinte é um profiler (`pyinstrument` ou `django-debug-toolbar`), não mais otimização de queries.

### 4.2 `people.manage` e `role.manage` sem âmbito ✅ reproduzido

- **Papéis** são de propósito globais: `apps/access/models.py:49` diz "Not tied to a single organization". Quem tem `role.manage` gere o catálogo de papéis. Faz sentido, mas é um poder grande e deve estar só em papéis de topo.
- **Pessoas:** `Person` tem `home_organization` e memberships, mas as ações de ciclo de vida usam `scoped = False`. **Reproduzido:** quem tem `people.manage` **só na Paróquia A** desativou uma pessoa que **só pertence à Paróquia B** (302, `active = False`). Isto contrasta com serviços e organizações, que agora estão limitados ao âmbito.

**Decisão necessária:** se a gestão de pessoas deve ser por organização, filtrar o alvo pelas pessoas com membership (ou `home_organization`) dentro das organizações onde o utilizador tem `people.manage`. Isto precisa de uma regra para pessoas com memberships em várias organizações. Se não, documentar que `people.manage` é global.

### 4.3 Coluna "Status" repetida 📖

**6 listagens** repetem a mesma coluna de estado (`sortable=True`, `filter=Filter(FilterKind.CHOICE, choices=…)`, `template="partials/pill.html"`): serviços, pedidos, incidentes, problemas, alterações e ofertas. A lista de tarefas usa um template próprio (`offerings/task_status.html`) e fica de fora.

**Proposta:** `status_column(choices, template="partials/pill.html")` ao lado de `service_column()` em `apps/common/tables/filters.py`. Ganho pequeno (~8 linhas por listagem), por isso só vale a pena junto com outra mudança nesses ficheiros.

### 4.4 Coluna "Service" da lista de ficheiros 📖

`apps/requests/views.py` (`FileListView`): chave `request.service.name`, `lookup="request__service_id"` e **sem `searchable=True`**. Por isso não passou para `service_column()`. Pode usar `service_column("request.service.name", lookup="request__service_id")` se a pesquisa por serviço também fizer sentido nessa lista, o que provavelmente é o comportamento esperado.

### 4.5 Código não usado mantido de propósito 📖

| Item | Estado | Recomendação |
|---|---|---|
| `can()` (`authorization.py`) | Só aparece na docstring do módulo | Remover, ou usar nos templates/views onde hoje se repete `visible_to(...).filter(pk=...).exists()` |
| `SoftDeleteQuerySet.trashed()` / `restore()`, `SoftDeleteModel.restore()` | 0 usos | Manter só se houver planos de uma "reciclagem" na UI. Caso contrário, remover |
| `ServiceOffering.current_version` | Só usado em testes. Atenção: `attachment.current_version` em `apps/requests/` é **outra** propriedade, essa sim usada | Remover ou passar para o helper de testes |
| `offering_totals` (`apps/offerings/productivity.py`) | Só usado em testes | Idem |

---

## Ordem recomendada

1. **Ações manuais (secção 1)** antes do próximo deploy.
2. **4.2:** decidir a regra de permissão (decisão de produto, não de código). A dúvida do `start` em 3.2 ficou resolvida: `start` exige agora uma tarefa atribuída.
3. **3.4 ponto 1:** libertar o lock durante o OCR, assim que o trabalho de documentos estabilizar.
4. **`ruff format .`** quando o trabalho em curso for commitado, para o CI ficar verde.
5. Refactor 3.8 num commit próprio com a suite a correr (3.1, 3.2 e 3.3 feitos em 2026-12-03).
