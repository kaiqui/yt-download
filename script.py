import os
import argparse
import re
from pytubefix import YouTube
from pytubefix.exceptions import PytubeFixError
from moviepy.editor import AudioFileClip
from rich import print
from rich.progress import Progress, BarColumn, DownloadColumn, TimeRemainingColumn
from rich.console import Console
from rich.panel import Panel
import time

console = Console()

def sanitize_filename(filename):
    """Remove caracteres inválidos para nomes de arquivos"""
    return re.sub(r'[\\/*?:"<>|]', "", filename)

def on_progress(stream, chunk, bytes_remaining, progress, task):
    total_size = stream.filesize
    bytes_downloaded = total_size - bytes_remaining
    progress.update(task, completed=bytes_downloaded, total=total_size)

def baixar_e_converter(url, pasta_saida='./'):
    os.makedirs(pasta_saida, exist_ok=True)
    arquivo_saida = None

    try:
        # Criar objeto YouTube com pytubefix
        yt = YouTube(
            url,
            on_progress_callback=None,  # Vamos registrar depois
            use_oauth=False,
            allow_oauth_cache=True
        )
        
        # Obter título e sanitizar
        titulo = yt.title
        titulo_safe = sanitize_filename(titulo)
        console.print(f"[bold cyan]Vídeo:[/bold cyan] {titulo}")
        console.print(f"[bold cyan]Duração:[/bold cyan] {yt.length//60}:{yt.length%60:02d}")
        
        # Obter a melhor stream de áudio disponível
        stream = yt.streams.filter(only_audio=True).order_by('abr').desc().first()
        
        if not stream:
            raise Exception("Nenhuma stream de áudio disponível. Tentando alternativa...")
        
        with Progress(
            "[progress.description]{task.description}",
            BarColumn(bar_width=None),
            "[progress.percentage]{task.percentage:>3.0f}%",
            DownloadColumn(),
            TimeRemainingColumn(),
            console=console
        ) as progress:
            task = progress.add_task(f"[yellow]Baixando áudio...", total=stream.filesize)
            
            # Registrar callback de progresso
            yt.register_on_progress_callback(lambda s, c, br: on_progress(s, c, br, progress, task))
            
            # Baixar o arquivo
            arquivo_temp = stream.download(
                output_path=pasta_saida,
                filename_prefix="temp_",
                skip_existing=False
            )
            
            # Converter para MP3
            progress.console.print(f"[green]✓ Download concluído! Convertendo para MP3...")
            
            # Gerar nome de arquivo seguro
            nome_arquivo = f"{titulo_safe[:100]}.mp3"
            arquivo_saida = os.path.join(pasta_saida, nome_arquivo)
            
            # Contador de tempo para conversão
            start_time = time.time()
            
            # Converter usando moviepy
            with AudioFileClip(arquivo_temp) as audio:
                audio.write_audiofile(arquivo_saida, logger=None)
            
            # Remover arquivo temporário
            os.remove(arquivo_temp)
            
            conversion_time = time.time() - start_time
            progress.console.print(f"[bold green]✓ Conversão concluída em {conversion_time:.1f} segundos!")

        print(Panel.fit(
            f"[bold green]Arquivo salvo em:\n[link file://{os.path.abspath(arquivo_saida)}]{os.path.abspath(arquivo_saida)}", 
            title="✅ Conversão Completa",
            subtitle=f"Tamanho: {os.path.getsize(arquivo_saida)//1024} KB"
        ))
        return arquivo_saida
        
    except PytubeFixError as e:
        console.print(f"[bold red]⚠️ Erro no pytubefix: {str(e)}")
        console.print(f"[yellow]Solução possível: Atualize o pytubefix com [bold]pip install --upgrade pytubefix")
    except Exception as e:
        console.print(f"[bold red]⚠️ Erro: {str(e)}")
        return None

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Baixar áudio do YouTube e converter para MP3')
    parser.add_argument('url', help='URL do vídeo do YouTube')
    parser.add_argument('-o', '--output', default='./', help='Pasta de saída (padrão: diretório atual)')
    args = parser.parse_args()

    print(Panel.fit(
        "[bold blue]YouTube para MP3[/bold blue] v2.0 (com pytubefix)", 
        subtitle="by DeepSeek",
        width=console.width
    ))
    baixar_e_converter(args.url, args.output)