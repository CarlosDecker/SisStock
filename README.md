<div align="center">

# 📦 SisStock

### Gestão de Estoque PEPS & Frente de Caixa (PDV)

**Controle de estoque inteligente, precisão contábil e agilidade nas vendas.**

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.1-000000?style=for-the-badge&logo=flask&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black)

[Sobre](#-sobre-o-projeto) • [Funcionalidades](#-funcionalidades) • [PEPS](#-metodologia-peps) • [Instalação](#-como-executar) • [Autor](#-autor)

</div>

---

## 📖 Sobre o projeto

O **SisStock** é uma aplicação web de gestão de estoque e Frente de Caixa (PDV), desenvolvida para auxiliar operações de varejo e pequenos comércios. O sistema integra o recebimento de mercadorias, o controle de lotes, as vendas e o acompanhamento gerencial em uma única plataforma.

Seu principal diferencial é a adoção da metodologia **PEPS (Primeiro a Entrar, Primeiro a Sair)**, que permite acompanhar o custo de aquisição de cada lote e calcular o custo das mercadorias vendidas (CMV) e o lucro bruto com base nas movimentações efetivas do estoque.

## 🚀 Funcionalidades

| Módulo | Recursos |
| :--- | :--- |
| 📦 **Estoque** | Cadastro de produtos, códigos de barras, categorias, estoque mínimo e consulta de saldos. |
| 📥 **Entrada de mercadorias** | Registro de lotes com quantidade, data de recebimento e custo unitário. |
| 🛒 **Frente de Caixa (PDV)** | Carrinho de vendas, consulta de produtos e baixa de estoque pelo método PEPS. |
| 📋 **Pedidos** | Reserva de mercadorias e confirmação de pagamento. |
| 📊 **Dashboard** | Indicadores gerenciais e acompanhamento por período. |
| 📑 **Relatórios** | Consulta de movimentações e exportação de dados em CSV. |
| 👥 **Usuários** | Autenticação, perfis de acesso e administração de contas. |
| 🛡️ **Auditoria** | Registro de eventos e acompanhamento de operações do sistema. |

## 🔄 Metodologia PEPS

O método **PEPS**, também conhecido como **FIFO (First In, First Out)**, prioriza a saída das unidades pertencentes aos lotes mais antigos.

```mermaid
flowchart LR
    A[Entrada de mercadorias] --> B[Registro por lote]
    B --> C[Estoque disponível]
    C --> D[Venda no PDV]
    D --> E[Baixa dos lotes mais antigos]
    E --> F[Apuração do CMV]
```

### Exemplo prático

| Lote | Quantidade | Custo unitário |
| :--- | ---: | ---: |
| Lote 01 — mais antigo | 10 | R$ 20,00 |
| Lote 02 — mais recente | 15 | R$ 25,00 |

Em uma venda de **12 unidades a R$ 40,00**, o sistema consome 10 unidades do primeiro lote e 2 do segundo.

| Indicador | Valor |
| :--- | ---: |
| Receita da venda | R$ 480,00 |
| CMV | R$ 250,00 |
| **Lucro bruto** | **R$ 230,00** |
| Estoque restante | 13 unidades |

> Exemplo ilustrativo: o lucro bruto não considera impostos, despesas operacionais ou outros encargos.

## 🛠️ Tecnologias e arquitetura

| Tecnologia | Finalidade |
| :--- | :--- |
| Python | Regras de negócio e processamento de dados |
| Flask | Aplicação web, rotas e sessões |
| PostgreSQL | Persistência de dados e transações |
| Psycopg | Comunicação com o banco de dados |
| HTML, CSS e JavaScript | Interface e interação com o usuário |
| python-dotenv | Carregamento das variáveis de ambiente |
| Gunicorn | Servidor WSGI disponível nas dependências |

```mermaid
flowchart TD
    A[Navegador] <--> B[Flask - app.py]
    B <--> C[Camada de dados - banco.py]
    C <--> D[(PostgreSQL)]
    B --- E[Templates e arquivos estáticos]
```

### Estrutura do repositório

```text
SisStock/
├── static/           # Recursos estáticos da interface
├── templates/        # Páginas HTML
├── app.py            # Aplicação Flask e rotas
├── banco.py          # Persistência e operações de estoque
├── manutencao.py     # Rotinas de manutenção
├── requirements.txt  # Dependências Python
├── .gitignore        # Arquivos ignorados pelo Git
└── README.md         # Documentação do projeto
```

## 🔐 Segurança e integridade

- Autenticação com armazenamento de senhas em formato hash.
- Controle de acesso baseado em perfis de usuário.
- Proteção CSRF nas operações que alteram dados.
- Expiração de sessão por inatividade.
- Limitação de tentativas de login.
- Transações e bloqueios de registros para preservar a consistência do estoque.
- Registro de eventos para auditoria.

## ⚙️ Como executar

### Pré-requisitos

- Python 3.10 ou superior (recomendado).
- PostgreSQL instalado ou acessível.
- Git e um navegador web.

### 1. Clone o repositório

```bash
git clone https://github.com/CarlosDecker/SisStock.git
cd SisStock
```

### 2. Crie um ambiente virtual

```bash
python -m venv .venv
```

**Windows (PowerShell):**

```powershell
.\.venv\Scripts\Activate.ps1
```

**Linux/macOS:**

```bash
source .venv/bin/activate
```

### 3. Instale as dependências

```bash
pip install -r requirements.txt
```

### 4. Configure o banco de dados

Crie um banco PostgreSQL chamado `sisstock` e um usuário com as permissões necessárias para criar e utilizar as tabelas da aplicação. Na raiz do projeto, crie um arquivo `.env`:

```dotenv
DATABASE_URL=postgresql://usuario:senha@localhost:5432/sisstock
SECRET_KEY=substitua_por_uma_chave_aleatoria_segura
PORT=8000
```

Para gerar uma chave segura:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

> Não publique o arquivo `.env` nem credenciais reais no GitHub.

### 5. Crie o usuário proprietário

```bash
python -m flask --app app criar-proprietario
```

Informe o nome, o usuário e a senha quando solicitado. A aplicação inicializa a estrutura do banco ao ser carregada.

### 6. Inicie o sistema

```bash
python app.py
```

Acesse **[http://127.0.0.1:8000](http://127.0.0.1:8000)** e entre com as credenciais cadastradas.

> As instruções acima destinam-se à execução local. Uma implantação em produção exige configuração específica de rede, HTTPS, segredos e servidor.

## 🤝 Contribuições

Sugestões, melhorias e correções podem ser encaminhadas por meio das [Issues](https://github.com/CarlosDecker/SisStock/issues) ou de pull requests.

## 👨‍💻 Autor

Desenvolvido por **Carlos Decker**.

[![GitHub](https://img.shields.io/badge/GitHub-CarlosDecker-181717?style=for-the-badge&logo=github)](https://github.com/CarlosDecker)

---

<div align="center">

⭐ Se o projeto foi útil, considere deixar uma estrela no repositório!

</div>
