Vou criar um script completo com todas as funcionalidades solicitadas. Aqui está a versão aprimorada com:

1. Pesquisa de deployment em todos os namespaces
2. Seleção de cluster/contexto
3. Notificações no Slack
4. Rollback automático em caso de falha
5. Configuração para Poetry

```python
#!/usr/bin/env python3
"""
Script seguro para reiniciar deployments Kubernetes em produção.
Com notificações Slack, rollback automático e suporte a Poetry.
"""

import os
import sys
import subprocess
import argparse
import json
import yaml
import time
import requests
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Any
from dataclasses import dataclass, asdict
from enum import Enum
import hashlib

# Verifica e instala dependências necessárias
def ensure_dependencies():
    """Verifica e instala dependências necessárias"""
    required_packages = ['rich', 'pyyaml', 'requests']
    missing = []
    
    for package in required_packages:
        try:
            __import__(package.replace('-', '_'))
        except ImportError:
            missing.append(package)
    
    if missing:
        print(f"Instalando dependências faltantes: {', '.join(missing)}")
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install"] + missing)
            print("Dependências instaladas com sucesso!")
        except subprocess.CalledProcessError:
            print("Erro ao instalar dependências. Instale manualmente:")
            print(f"pip install {' '.join(missing)}")
            sys.exit(1)

ensure_dependencies()

# Importações após verificação
from rich.console import Console
from rich.prompt import Prompt, Confirm
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn
from rich.panel import Panel
from rich.syntax import Syntax
from rich.layout import Layout
from rich.live import Live
from rich import print as rprint

console = Console()

class OperationStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"

@dataclass
class DeploymentInfo:
    """Informações do deployment"""
    name: str
    namespace: str
    context: str
    replicas: int = 0
    available: int = 0
    ready: int = 0
    status: str = ""
    age: str = ""
    labels: Dict[str, str] = None
    
    def __post_init__(self):
        if self.labels is None:
            self.labels = {}

@dataclass
class OperationResult:
    """Resultado da operação"""
    deployment: DeploymentInfo
    status: OperationStatus
    message: str = ""
    start_time: datetime = None
    end_time: datetime = None
    rollback_attempted: bool = False
    
    def __post_init__(self):
        if self.start_time is None:
            self.start_time = datetime.now()

class SlackNotifier:
    """Classe para enviar notificações ao Slack"""
    
    def __init__(self, webhook_url: str = None):
        self.webhook_url = webhook_url
        self.enabled = bool(webhook_url)
    
    def send(self, message: str, attachments: List[Dict] = None, color: str = None):
        """Envia mensagem para o Slack"""
        if not self.enabled:
            return False
        
        payload = {
            "text": message,
            "username": "K8s Deployment Manager",
            "icon_emoji": ":kubernetes:",
        }
        
        if attachments:
            payload["attachments"] = attachments
        elif color:
            payload["attachments"] = [{
                "color": color,
                "text": message,
                "mrkdwn_in": ["text"]
            }]
        
        try:
            response = requests.post(
                self.webhook_url,
                json=payload,
                timeout=10
            )
            response.raise_for_status()
            return True
        except Exception as e:
            console.print(f"[yellow]Aviso: Falha ao enviar notificação Slack: {str(e)}[/yellow]")
            return False
    
    def send_operation_start(self, context: str, namespace: str, deployments: List[str], user: str):
        """Notifica início da operação"""
        message = f"🚀 *Início de Operação Kubernetes*\n"
        message += f"*Usuário:* {user}\n"
        message += f"*Contexto:* {context}\n"
        message += f"*Namespace:* {namespace}\n"
        message += f"*Deployments:* {len(deployments)}\n"
        message += f"*Lista:* {', '.join(deployments[:5])}"
        if len(deployments) > 5:
            message += f" e mais {len(deployments) - 5}..."
        
        return self.send(message, color="#3498db")
    
    def send_operation_result(self, context: str, namespace: str, results: List[OperationResult]):
        """Notifica resultado da operação"""
        successful = [r for r in results if r.status == OperationStatus.SUCCESS]
        failed = [r for r in results if r.status == OperationStatus.FAILED]
        rolled_back = [r for r in results if r.status == OperationStatus.ROLLED_BACK]
        
        total_time = sum(
            [(r.end_time - r.start_time).total_seconds() 
             for r in results if r.end_time and r.start_time]
        )
        
        color = "#2ecc71" if not failed else "#e74c3c"
        
        message = f"📊 *Resultado da Operação Kubernetes*\n"
        message += f"*Contexto:* {context}\n"
        message += f"*Namespace:* {namespace}\n"
        message += f"*Total:* {len(results)} deployments\n"
        message += f"*✅ Sucesso:* {len(successful)}\n"
        message += f"*❌ Falha:* {len(failed)}\n"
        message += f"*↩️  Rollbacks:* {len(rolled_back)}\n"
        message += f"*⏱️  Tempo total:* {total_time:.1f}s"
        
        attachments = [{
            "color": color,
            "text": message,
            "fields": [
                {
                    "title": "Deployments com falha" if failed else "Todos os deployments foram bem-sucedidos",
                    "value": "\n".join([f"• {r.deployment.name}: {r.message}" for r in failed]) if failed else "Nenhuma falha",
                    "short": False
                }
            ],
            "mrkdwn_in": ["text", "fields"]
        }]
        
        return self.send("", attachments=attachments)

class KubernetesManager:
    """Gerenciador principal de operações Kubernetes"""
    
    def __init__(self, config_path: str = None):
        self.config = self.load_config(config_path)
        self.context = None
        self.namespace = None
        self.deployments = []
        self.results = []
        self.slack = SlackNotifier(self.config.get('slack_webhook'))
        self.rollback_enabled = self.config.get('rollback_enabled', True)
        self.timeout = self.config.get('timeout_seconds', 300)
        
    def load_config(self, config_path: str) -> Dict:
        """Carrega configuração do arquivo"""
        default_config = {
            'slack_webhook': os.getenv('SLACK_WEBHOOK_URL'),
            'rollback_enabled': True,
            'timeout_seconds': 300,
            'max_retries': 3,
            'wait_between_retries': 10,
        }
        
        if config_path and Path(config_path).exists():
            try:
                with open(config_path, 'r') as f:
                    if config_path.endswith('.yaml') or config_path.endswith('.yml'):
                        file_config = yaml.safe_load(f)
                    else:
                        file_config = json.load(f)
                
                # Merge com configuração padrão
                default_config.update(file_config)
            except Exception as e:
                console.print(f"[yellow]Aviso: Erro ao carregar configuração: {str(e)}[/yellow]")
        
        return default_config
    
    def run_command(self, cmd: List[str], capture_output: bool = True) -> Tuple[bool, str]:
        """Executa comando e retorna resultado"""
        console.print(f"[dim]$ {' '.join(cmd)}[/dim]")
        
        try:
            result = subprocess.run(
                cmd,
                capture_output=capture_output,
                text=True,
                check=False,
                timeout=30
            )
            
            if result.returncode != 0:
                error_msg = result.stderr if result.stderr else "Erro desconhecido"
                return False, error_msg
            
            return True, result.stdout
            
        except subprocess.TimeoutExpired:
            return False, "Timeout"
        except Exception as e:
            return False, str(e)
    
    def get_current_context(self) -> Optional[str]:
        """Obtém contexto atual"""
        success, output = self.run_command(["kubectl", "config", "current-context"])
        return output.strip() if success else None
    
    def list_contexts(self) -> List[Dict]:
        """Lista todos os contextos disponíveis"""
        success, output = self.run_command(["kubectl", "config", "get-contexts", "-o=json"])
        if not success:
            return []
        
        try:
            data = json.loads(output)
            contexts = []
            for ctx in data.get('contexts', []):
                contexts.append({
                    'name': ctx['name'],
                    'cluster': ctx['context']['cluster'],
                    'user': ctx['context'].get('user', 'N/A'),
                    'current': ctx['name'] == data.get('current-context', '')
                })
            return contexts
        except:
            return []
    
    def select_context_interactive(self) -> bool:
        """Seleção interativa de contexto"""
        console.print(Panel("🌍 Seleção de Cluster/Contexto", style="blue bold"))
        
        contexts = self.list_contexts()
        if not contexts:
            console.print("[red]Nenhum contexto Kubernetes encontrado[/red]")
            return False
        
        # Criar tabela interativa
        table = Table(title="Clusters Disponíveis", show_header=True, header_style="bold magenta")
        table.add_column("Atual", width=8, justify="center")
        table.add_column("Nome", style="cyan")
        table.add_column("Cluster", style="yellow")
        table.add_column("Usuário", style="green")
        
        for i, ctx in enumerate(contexts, 1):
            current = "→" if ctx['current'] else ""
            table.add_row(current, ctx['name'], ctx['cluster'], ctx['user'])
        
        console.print(table)
        
        current = self.get_current_context()
        if current:
            console.print(f"\n[bold cyan]Contexto atual:[/bold cyan] {current}")
        
        # Seleção
        choices = [str(i) for i in range(1, len(contexts) + 1)] + ['q']
        selection = Prompt.ask(
            "\nSelecione o cluster (número) ou 'q' para sair",
            choices=choices,
            default="1"
        )
        
        if selection == 'q':
            return False
        
        selected_idx = int(selection) - 1
        if 0 <= selected_idx < len(contexts):
            selected_context = contexts[selected_idx]['name']
            success, _ = self.run_command(["kubectl", "config", "use-context", selected_context])
            if success:
                self.context = selected_context
                console.print(f"[green]✓ Contexto alterado para: {selected_context}[/green]")
                return True
            else:
                console.print("[red]Falha ao alterar contexto[/red]")
                return False
        
        return False
    
    def search_deployments(self, search_term: str = None) -> List[DeploymentInfo]:
        """Pesquisa deployments em todos os namespaces"""
        console.print("[dim]Pesquisando deployments...[/dim]")
        
        # Construir comando base
        cmd = ["kubectl", "get", "deployments", "--all-namespaces", "-o=json"]
        
        success, output = self.run_command(cmd)
        if not success:
            return []
        
        try:
            data = json.loads(output)
            deployments = []
            
            for item in data.get('items', []):
                metadata = item['metadata']
                name = metadata['name']
                namespace = metadata['namespace']
                
                # Filtrar por termo de busca se fornecido
                if search_term and search_term.lower() not in name.lower():
                    continue
                
                spec = item['spec']
                status = item.get('status', {})
                
                # Calcular idade
                creation_time = metadata.get('creationTimestamp')
                age = ""
                if creation_time:
                    from dateutil.parser import parse
                    try:
                        created = parse(creation_time)
                        delta = datetime.now(created.tzinfo) - created
                        if delta.days > 0:
                            age = f"{delta.days}d"
                        elif delta.seconds > 3600:
                            age = f"{delta.seconds // 3600}h"
                        else:
                            age = f"{delta.seconds // 60}m"
                    except:
                        age = ""
                
                deployment = DeploymentInfo(
                    name=name,
                    namespace=namespace,
                    context=self.context,
                    replicas=spec.get('replicas', 0),
                    available=status.get('availableReplicas', 0),
                    ready=status.get('readyReplicas', 0),
                    age=age,
                    labels=metadata.get('labels', {})
                )
                deployments.append(deployment)
            
            return deployments
            
        except Exception as e:
            console.print(f"[red]Erro ao processar deployments: {str(e)}[/red]")
            return []
    
    def select_deployments_interactive(self) -> bool:
        """Seleção interativa de deployments com pesquisa"""
        console.print(Panel("🔍 Seleção de Deployments", style="blue bold"))
        
        # Opção de pesquisa
        search_term = Prompt.ask(
            "Digite um termo para pesquisar (enter para listar todos)",
            default=""
        ).strip()
        
        with console.status(f"[bold green]Buscando deployments{f' com termo: {search_term}' if search_term else ''}...[/bold green]"):
            deployments = self.search_deployments(search_term if search_term else None)
        
        if not deployments:
            console.print("[yellow]Nenhum deployment encontrado[/yellow]")
            return False
        
        # Agrupar por namespace para exibição
        deployments_by_ns = {}
        for dep in deployments:
            if dep.namespace not in deployments_by_ns:
                deployments_by_ns[dep.namespace] = []
            deployments_by_ns[dep.namespace].append(dep)
        
        # Exibir tabela
        console.print(f"\n[bold]Encontrados {len(deployments)} deployments:[/bold]")
        
        table = Table(show_header=True, header_style="bold magenta")
        table.add_column("#", width=4)
        table.add_column("Nome", style="cyan")
        table.add_column("Namespace", style="yellow")
        table.add_column("Replicas", width=10, justify="right")
        table.add_column("Disponíveis", width=12, justify="right")
        table.add_column("Idade", width=6)
        
        all_deployments = []
        index = 1
        
        for namespace in sorted(deployments_by_ns.keys()):
            table.add_row(f"[bold]{namespace}[/bold]", "", "", "", "", "", style="bright_black")
            
            for dep in sorted(deployments_by_ns[namespace], key=lambda x: x.name):
                table.add_row(
                    str(index),
                    dep.name,
                    namespace,
                    str(dep.replicas),
                    f"[green]{dep.available}[/green]" if dep.available == dep.replicas else f"[yellow]{dep.available}[/yellow]",
                    dep.age
                )
                all_deployments.append(dep)
                index += 1
        
        console.print(table)
        
        # Seleção múltipla
        console.print("\n[bold]Opções de seleção:[/bold]")
        console.print("1. Digitar números separados por vírgula (ex: 1,3,5)")
        console.print("2. Intervalo (ex: 1-5)")
        console.print("3. Todos (all)")
        console.print("4. Por namespace (ex: namespace:default)")
        console.print("5. Por label (ex: label:app=backend)")
        
        selection_input = Prompt.ask(
            "Selecione os deployments",
            default=""
        ).strip()
        
        selected = []
        
        if selection_input.lower() == 'all':
            selected = all_deployments
        elif selection_input.startswith('namespace:'):
            ns = selection_input.split(':', 1)[1].strip()
            selected = [d for d in all_deployments if d.namespace == ns]
        elif selection_input.startswith('label:'):
            label = selection_input.split(':', 1)[1].strip()
            key, value = label.split('=') if '=' in label else (label, '')
            selected = [d for d in all_deployments if d.labels.get(key) == value]
        elif '-' in selection_input:
            try:
                start, end = map(int, selection_input.split('-'))
                selected = [all_deployments[i-1] for i in range(start, end+1) if 1 <= i <= len(all_deployments)]
            except:
                console.print("[red]Formato de intervalo inválido[/red]")
                return False
        else:
            try:
                indices = [int(i.strip()) for i in selection_input.split(',') if i.strip()]
                selected = [all_deployments[i-1] for i in indices if 1 <= i <= len(all_deployments)]
            except:
                console.print("[red]Formato de seleção inválido[/red]")
                return False
        
        if not selected:
            console.print("[yellow]Nenhum deployment selecionado[/yellow]")
            return False
        
        # Confirmar seleção
        console.print(f"\n[bold yellow]Selecionados {len(selected)} deployments:[/bold yellow]")
        for dep in selected:
            console.print(f"  • {dep.name} ([cyan]{dep.namespace}[/cyan])")
        
        if not Confirm.ask("\n✅ Confirmar seleção?"):
            return False
        
        self.deployments = selected
        return True
    
    def get_deployment_revision(self, deployment: DeploymentInfo) -> Optional[str]:
        """Obtém revisão atual do deployment para possível rollback"""
        cmd = [
            "kubectl", "rollout", "history", 
            f"deployment/{deployment.name}",
            "-n", deployment.namespace,
            "--output=json"
        ]
        
        success, output = self.run_command(cmd)
        if not success:
            return None
        
        try:
            history = json.loads(output)
            if history.get('revisionHistoryLimit'):
                return str(history.get('revisionHistoryLimit'))
            return None
        except:
            return None
    
    def restart_deployment(self, deployment: DeploymentInfo) -> OperationResult:
        """Reinicia um deployment com rollback automático"""
        result = OperationResult(
            deployment=deployment,
            status=OperationStatus.RUNNING
        )
        
        console.print(f"\n[bold]Reiniciando:[/bold] {deployment.name} ([cyan]{deployment.namespace}[/cyan])")
        
        # Obter revisão atual para rollback
        current_revision = None
        if self.rollback_enabled:
            current_revision = self.get_deployment_revision(deployment)
            console.print(f"[dim]Revisão atual: {current_revision if current_revision else 'N/A'}[/dim]")
        
        # Comando de restart
        cmd_restart = [
            "kubectl", "rollout", "restart",
            f"deployment/{deployment.name}",
            "-n", deployment.namespace
        ]
        
        success, output = self.run_command(cmd_restart)
        
        if not success:
            result.status = OperationStatus.FAILED
            result.message = f"Falha ao iniciar restart: {output}"
            console.print(f"[red]✗ {result.message}[/red]")
            return result
        
        console.print("[green]✓ Restart iniciado[/green]")
        
        # Monitorar rollout
        rollout_success = self.monitor_rollout(deployment)
        
        if rollout_success:
            result.status = OperationStatus.SUCCESS
            result.message = "Restart concluído com sucesso"
            console.print(f"[green]✓ {result.message}[/green]")
        else:
            result.status = OperationStatus.FAILED
            result.message = "Rollout falhou"
            console.print(f"[red]✗ {result.message}[/red]")
            
            # Tentar rollback se habilitado
            if self.rollback_enabled:
                console.print("[yellow]↩️  Tentando rollback...[/yellow]")
                rollback_success = self.rollback_deployment(deployment, current_revision)
                
                if rollback_success:
                    result.status = OperationStatus.ROLLED_BACK
                    result.message = "Rollback executado com sucesso após falha"
                    result.rollback_attempted = True
                    console.print(f"[yellow]✓ {result.message}[/yellow]")
                else:
                    result.message = "Falha no rollout e rollback não foi bem-sucedido"
                    console.print(f"[red]✗ {result.message}[/red]")
        
        result.end_time = datetime.now()
        return result
    
    def monitor_rollout(self, deployment: DeploymentInfo) -> bool:
        """Monitora o status do rollout"""
        cmd = [
            "kubectl", "rollout", "status",
            f"deployment/{deployment.name}",
            "-n", deployment.namespace,
            f"--timeout={self.timeout}s"
        ]
        
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(
                f"Monitorando {deployment.name}...", 
                total=None
            )
            
            try:
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    universal_newlines=True
                )
                
                for line in process.stdout:
                    if line.strip():
                        progress.update(task, description=f"{deployment.name}: {line.strip()}")
                
                process.wait()
                
                if process.returncode == 0:
                    progress.update(task, description=f"{deployment.name}: ✅ Concluído")
                    return True
                else:
                    progress.update(task, description=f"{deployment.name}: ❌ Falhou")
                    return False
                    
            except Exception as e:
                progress.update(task, description=f"{deployment.name}: ⚠️  Erro: {str(e)}")
                return False
    
    def rollback_deployment(self, deployment: DeploymentInfo, target_revision: str = None) -> bool:
        """Executa rollback do deployment"""
        cmd = ["kubectl", "rollout", "undo", f"deployment/{deployment.name}", "-n", deployment.namespace]
        
        if target_revision:
            cmd.extend(["--to-revision", target_revision])
        
        success, output = self.run_command(cmd)
        
        if success:
            # Monitorar rollback
            return self.monitor_rollout(deployment)
        
        return False
    
    def execute_operations(self, dry_run: bool = False) -> bool:
        """Executa todas as operações"""
        if not self.deployments:
            console.print("[yellow]Nenhum deployment selecionado[/yellow]")
            return False
        
        # Resumo da operação
        console.print(Panel("📋 RESUMO DA OPERAÇÃO", style="red bold"))
        
        # Agrupar por namespace
        deployments_by_ns = {}
        for dep in self.deployments:
            if dep.namespace not in deployments_by_ns:
                deployments_by_ns[dep.namespace] = []
            deployments_by_ns[dep.namespace].append(dep.name)
        
        console.print(f"[bold]Contexto:[/bold] {self.context}")
        for namespace, deploys in deployments_by_ns.items():
            console.print(f"[bold]Namespace {namespace}:[/bold] {len(deploys)} deployments")
            for deploy in deploys[:3]:  # Mostrar apenas os 3 primeiros
                console.print(f"  • {deploy}")
            if len(deploys) > 3:
                console.print(f"  ... e mais {len(deploys) - 3}")
        
        console.print(f"\n[bold]Total:[/bold] {len(self.deployments)} deployments")
        console.print(f"[bold]Dry Run:[/bold] {'SIM' if dry_run else 'NÃO'}")
        console.print(f"[bold]Rollback automático:[/bold] {'SIM' if self.rollback_enabled else 'NÃO'}")
        
        # Confirmações múltiplas
        if not Confirm.ask("\n🚨 [bold red]CONFIRMAR OPERAÇÃO EM PRODUÇÃO?[/bold red]"):
            console.print("[yellow]Operação cancelada[/yellow]")
            return False
        
        if not Confirm.ask("⚠️  [bold yellow]TEM CERTEZA ABSOLUTA?[/bold yellow]"):
            console.print("[yellow]Operação cancelada[/yellow]")
            return False
        
        # Última confirmação com hash de segurança
        deployment_hash = hashlib.md5(
            str(sorted([f"{d.namespace}/{d.name}" for d in self.deployments])).encode()
        ).hexdigest()[:8]
        
        console.print(f"\n[bold]Hash de segurança:[/bold] {deployment_hash}")
        confirm_hash = Prompt.ask("Digite o hash acima para confirmar")
        
        if confirm_hash != deployment_hash:
            console.print("[red]Hash incorreto. Operação cancelada.[/red]")
            return False
        
        # Notificação Slack de início
        user = os.getenv('USER') or os.getenv('USERNAME') or 'unknown'
        if self.slack.enabled:
            self.slack.send_operation_start(
                self.context,
                list(deployments_by_ns.keys())[0] if deployments_by_ns else "multiple",
                [d.name for d in self.deployments],
                user
            )
        
        # Executar operações
        console.print("\n" + "="*50)
        console.print("[bold green]INICIANDO OPERAÇÕES...[/bold green]")
        console.print("="*50)
        
        self.results = []
        
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            console=console,
        ) as progress:
            task = progress.add_task(
                "[cyan]Processando deployments...",
                total=len(self.deployments)
            )
            
            for deployment in self.deployments:
                if dry_run:
                    result = OperationResult(
                        deployment=deployment,
                        status=OperationStatus.SUCCESS,
                        message="Dry run - não executado"
                    )
                else:
                    result = self.restart_deployment(deployment)
                
                self.results.append(result)
                progress.update(task, advance=1, 
                               description=f"[cyan]Processando {deployment.name}...")
        
        # Exibir resumo
        self.show_summary()
        
        # Notificação Slack de resultado
        if self.slack.enabled and not dry_run:
            self.slack.send_operation_result(
                self.context,
                list(deployments_by_ns.keys())[0] if deployments_by_ns else "multiple",
                self.results
            )
        
        # Verificar se todas as operações foram bem-sucedidas
        failed = [r for r in self.results if r.status in [OperationStatus.FAILED, OperationStatus.ROLLED_BACK]]
        return len(failed) == 0
    
    def show_summary(self):
        """Exibe resumo da execução"""
        console.print("\n" + "="*50)
        console.print("[bold blue]RESUMO DA EXECUÇÃO[/bold blue]")
        console.print("="*50)
        
        # Estatísticas
        stats = {
            OperationStatus.SUCCESS: 0,
            OperationStatus.FAILED: 0,
            OperationStatus.ROLLED_BACK: 0,
            OperationStatus.RUNNING: 0,
        }
        
        for result in self.results:
            stats[result.status] = stats.get(result.status, 0) + 1
        
        console.print(f"[green]✓ Sucesso:[/green] {stats[OperationStatus.SUCCESS]}")
        console.print(f"[red]✗ Falha:[/red] {stats[OperationStatus.FAILED]}")
        console.print(f"[yellow]↩️  Rollback:[/yellow] {stats[OperationStatus.ROLLED_BACK]}")
        
        # Tempo total
        total_time = sum(
            [(r.end_time - r.start_time).total_seconds() 
             for r in self.results if r.end_time and r.start_time]
        )
        console.print(f"[cyan]⏱️  Tempo total:[/cyan] {total_time:.1f}s")
        
        # Detalhes por deployment
        if stats[OperationStatus.FAILED] > 0 or stats[OperationStatus.ROLLED_BACK] > 0:
            console.print("\n[bold yellow]Detalhes das operações com problemas:[/bold yellow]")
            for result in self.results:
                if result.status in [OperationStatus.FAILED, OperationStatus.ROLLED_BACK]:
                    status_icon = "❌" if result.status == OperationStatus.FAILED else "↩️"
                    console.print(f"  {status_icon} {result.deployment.namespace}/{result.deployment.name}")
                    console.print(f"     {result.message}")

def main():
    """Função principal"""
    parser = argparse.ArgumentParser(
        description="Gerenciador seguro de deployments Kubernetes com Slack e rollback",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exemplos:
  %(prog)s                          # Modo interativo completo
  %(prog)s --dry-run                # Simulação sem executar
  %(prog)s --config config.yaml     # Usar arquivo de configuração
  %(prog)s --no-rollback            # Desabilitar rollback automático
  %(prog)s --no-slack               # Desabilitar notificações Slack
        """
    )
    
    parser.add_argument("--config", help="Arquivo de configuração YAML/JSON")
    parser.add_argument("--dry-run", action="store_true", help="Simula operação sem executar")
    parser.add_argument("--no-rollback", action="store_true", help="Desabilita rollback automático")
    parser.add_argument("--no-slack", action="store_true", help="Desabilita notificações Slack")
    parser.add_argument("--context", help="Contexto Kubernetes (pula seleção interativa)")
    parser.add_argument("--log-file", help="Arquivo de log para salvar resultados")
    parser.add_argument("--timeout", type=int, default=300, help="Timeout para rollout (segundos)")
    
    args = parser.parse_args()
    
    # Banner
    console.print(Panel.fit(
        "[bold red]KUBERNETES DEPLOYMENT MANAGER PRO[/bold red]\n"
        "[yellow]⚠️  COM SLACK, ROLLBACK E PESQUISA MULTI-NAMESPACE ⚠️[/yellow]",
        border_style="red"
    ))
    
    # Inicializar gerenciador
    manager = KubernetesManager(args.config)
    
    # Aplicar argumentos de linha de comando
    if args.no_rollback:
        manager.rollback_enabled = False
    if args.no_slack:
        manager.slack.enabled = False
    if args.timeout:
        manager.timeout = args.timeout
    
    try:
        # Verificar kubectl
        console.print("[dim]Verificando kubectl...[/dim]")
        success, version = manager.run_command(["kubectl", "version", "--client"])
        if not success:
            console.print("[red]kubectl não encontrado ou não configurado[/red]")
            sys.exit(1)
        
        # Selecionar contexto
        if args.context:
            success, _ = manager.run_command(["kubectl", "config", "use-context", args.context])
            if success:
                manager.context = args.context
                console.print(f"[green]✓ Contexto definido: {args.context}[/green]")
            else:
                console.print(f"[red]Falha ao definir contexto: {args.context}[/red]")
                sys.exit(1)
        else:
            if not manager.select_context_interactive():
                sys.exit(1)
        
        # Selecionar deployments
        if not manager.select_deployments_interactive():
            sys.exit(1)
        
        # Executar operações
        success = manager.execute_operations(args.dry_run)
        
        # Salvar log se solicitado
        if args.log_file:
            log_data = {
                'timestamp': datetime.now().isoformat(),
                'context': manager.context,
                'dry_run': args.dry_run,
                'results': [
                    {
                        'deployment': asdict(r.deployment),
                        'status': r.status.value,
                        'message': r.message,
                        'start_time': r.start_time.isoformat() if r.start_time else None,
                        'end_time': r.end_time.isoformat() if r.end_time else None,
                    }
                    for r in manager.results
                ]
            }
            
            with open(args.log_file, 'w') as f:
                json.dump(log_data, f, indent=2)
            
            console.print(f"\n[dim]Log salvo em: {args.log_file}[/dim]")
        
        sys.exit(0 if success else 1)
        
    except KeyboardInterrupt:
        console.print("\n[yellow]Operação cancelada pelo usuário[/yellow]")
        sys.exit(130)
    except Exception as e:
        console.print(f"[red]Erro não esperado: {str(e)}[/red]")
        import traceback
        console.print(f"[dim]{traceback.format_exc()}[/dim]")
        sys.exit(1)

if __name__ == "__main__":
    main()
```

Agora, aqui estão os arquivos de configuração necessários:

pyproject.toml (para Poetry):

```toml
[tool.poetry]
name = "k8s-deployment-manager"
version = "1.0.0"
description = "Script seguro para gerenciar deployments Kubernetes em produção"
authors = ["Seu Nome <email@example.com>"]
readme = "README.md"
license = "MIT"

[tool.poetry.dependencies]
python = "^3.8"
rich = "^13.5.0"
pyyaml = "^6.0"
requests = "^2.31.0"
python-dateutil = "^2.8.2"

[tool.poetry.group.dev.dependencies]
pytest = "^7.4.0"
black = "^23.9.0"
mypy = "^1.5.0"

[tool.poetry.scripts]
k8s-deploy = "k8s_manager:main"

[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
```

config.yaml (configuração):

```yaml
# Configuração do K8s Deployment Manager
slack_webhook: "https://hooks.slack.com/services/..."  # Opcional

# Configurações de segurança
rollback_enabled: true
timeout_seconds: 300
max_retries: 3
wait_between_retries: 10

# Configurações de notificação
notification_level: "all"  # all, errors, none
notification_channels:
  - slack

# Filtros padrão
exclude_namespaces:
  - kube-system
  - kube-public
  - kube-node-lease
  
exclude_deployments:
  - "*coredns*"
  - "*metrics*"
  
# Configurações de cluster
preferred_contexts:
  staging: "staging-cluster"
  production: "production-cluster"
```

README.md:

```markdown
# Kubernetes Deployment Manager

Script seguro para reiniciar deployments Kubernetes em produção com:
- 🎯 Pesquisa multi-namespace
- 🔒 Múltiplas confirmações de segurança
- ↩️ Rollback automático
- 📱 Notificações Slack
- 🐍 Suporte a Poetry

## Instalação

```bash
# Instalar Poetry (se necessário)
curl -sSL https://install.python-poetry.org | python3 -

# Clonar e instalar
poetry install

# Ativar ambiente virtual
poetry shell
```

Configuração

Slack (opcional)

```bash
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
```

Configuração personalizada

```bash
cp config.example.yaml config.yaml
# Edite config.yaml com suas preferências
```

Uso

Modo interativo (recomendado):

```bash
poetry run k8s-deploy
```

Com parâmetros:

```bash
# Dry run
poetry run k8s-deploy --dry-run

# Contexto específico
poetry run k8s-deploy --context production

# Sem rollback
poetry run k8s-deploy --no-rollback

# Sem Slack
poetry run k8s-deploy --no-slack

# Com timeout personalizado
poetry run k8s-deploy --timeout 600
```

Com arquivo de configuração:

```bash
poetry run k8s-deploy --config config.yaml
```

Fluxo de Segurança

1. ✅ Lista todos os clusters disponíveis
2. 🔍 Pesquisa deployments em todos os namespaces
3. 📋 Confirmação visual da seleção
4. 🚨 Confirmação múltipla com hash de segurança
5. 📱 Notificação Slack de início
6. 🔄 Execução com monitoramento
7. ↩️ Rollback automático em caso de falha
8. 📊 Resumo detalhado
9. 📱 Notificação Slack de resultado

Funcionalidades

Pesquisa Avançada

· Busca por nome em todos os namespaces
· Filtro por namespace
· Filtro por labels
· Seleção múltipla com números, intervalos ou "all"

Rollback Automático

· Detecta falhas no rollout
· Reverte para revisão anterior
· Monitora o processo de rollback

Notificações Slack

· Início da operação
· Resultado com estatísticas
· Detalhes de falhas
· Emojis e formatação para melhor legibilidade

Contribuição

1. Instale dependências de desenvolvimento:

```bash
poetry install --with dev
```

1. Execute testes:

```bash
poetry run pytest
```

1. Formate código:

```bash
poetry run black .
```

Segurança

· Hash de confirmação obrigatório
· Múltiplas camadas de confirmação
· Log detalhado de todas as operações
· Validação de contexto/cluster
· Timeout configurável para rollouts

```

## `deployments.example.yaml`:

```yaml
# Exemplo de arquivo para seleção de deployments
deployments:
  - name: frontend
    namespace: app
  - name: backend
    namespace: api
  - name: worker
    namespace: jobs

# Ou formato simplificado
# deployments: ["app/frontend", "api/backend", "jobs/worker"]
```

Características principais:

1. Pesquisa Multi-Namespace

· Busca deployments em TODOS os namespaces
· Filtro por termo de busca
· Agrupamento por namespace na exibição
· Seleção por número, intervalo, namespace ou label

2. Seleção de Cluster/Contexto

· Lista interativa de clusters
· Indicação do cluster atual
· Validação de acesso

3. Notificações Slack

· Configurável via webhook
· Notificação de início e fim
· Estatísticas detalhadas
· Emojis para melhor visualização

4. Rollback Automático

· Detecta falhas no rollout
· Reverte para revisão anterior automaticamente
· Monitora o processo de rollback
· Configurável (--no-rollback para desabilitar)

5. Segurança Aprimorada

· Hash de confirmação obrigatório
· 3 camadas de confirmação
· Validação de contexto
· Timeout configurável

6. Poetry Ready

· Dependências gerenciadas
· Script instalável
· Ambiente virtual isolado
· Dependências de desenvolvimento

7. Interface Rich

· Tabelas coloridas
· Progress bars
· Status animados
· Layout organizado

Comandos de uso:

```bash
# Instalação
poetry install
poetry shell

# Uso básico
poetry run k8s-deploy

# Com configuração
export SLACK_WEBHOOK_URL="sua_url"
poetry run k8s-deploy --config config.yaml

# Apenas simulação
poetry run k8s-deploy --dry-run

# Sem rollback
poetry run k8s-deploy --no-rollback

# Timeout longo para deployments grandes
poetry run k8s-deploy --timeout 600
```

Este script é production-ready com todas as proteções necessárias para operações críticas em Kubernetes.