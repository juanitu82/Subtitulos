#!/usr/bin/env python3
"""
Monitor automático para detectar archivos de video y descargar subtítulos de Subdivx
Busca subcarpetas y archivos sueltos MP4/MKV y descarga subtítulos compatibles
"""

import os
import re
import json
import time
import zipfile
import rarfile
import requests
from pathlib import Path
from datetime import datetime
from bs4 import BeautifulSoup
import schedule
import logging
import tempfile
import shutil
import sys

# Configurar encoding UTF-8 para Windows
if sys.platform == "win32":
    try:
        # Cambiar codepage a UTF-8
        os.system('chcp 65001 >nul 2>nul')
        # Reconfigurar stdout y stderr
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except:
        pass  # Si falla, continuamos sin emojis

# Configurar logging con encoding UTF-8
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('subtitle_monitor.log', encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)

# Diccionario de emojis con fallbacks para sistemas que no los soportan
EMOJI_FALLBACKS = {
    '🔍': '[SEARCH]',
    '📹': '[VIDEO]',
    '📁': '[FOLDER]',
    '⏭️': '[SKIP]',
    '✅': '[OK]',
    '❌': '[ERROR]',
    '🎬': '[MOVIE]',
    '📋': '[LIST]',
    '🏆': '[BEST]',
    '⬇️': '[DOWN]',
    '💾': '[SAVE]',
    '🎉': '[SUCCESS]',
    '📊': '[STATS]',
    'ℹ️': '[INFO]',
    '🕐': '[TIME]'
}

def safe_log(level, message):
    """Log con manejo seguro de emojis"""
    try:
        logging.log(level, message)
    except UnicodeEncodeError:
        # Reemplazar emojis con texto alternativo
        safe_message = message
        for emoji, fallback in EMOJI_FALLBACKS.items():
            safe_message = safe_message.replace(emoji, fallback)
        logging.log(level, safe_message)

# Crear funciones de logging seguras
def log_info(message):
    safe_log(logging.INFO, message)

def log_error(message):
    safe_log(logging.ERROR, message)

def log_warning(message):
    safe_log(logging.WARNING, message)

class VideoSubtitleMonitor:
    def __init__(self, video_dirs, config_file='monitor_config.json'):
        self.video_dirs = [Path(d) for d in video_dirs]
        self.config_file = config_file
        self.base_url = "https://www.subdivx.com"
        self.search_url = f"{self.base_url}/index.php"
        
        # Extensiones de video soportadas
        self.video_extensions = {'.mp4', '.mkv'}
        
        # Configurar sesión HTTP
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'es-ES,es;q=0.8,en-US;q=0.5,en;q=0.3',
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive'
        })
        
        # Cargar configuración
        self.config = self.load_config()
    
    def load_config(self):
        """Cargar configuración de videos procesados"""
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
        except Exception as e:
            log_error(f"Error cargando config: {e}")
        
        return {
            'processed_videos': {},
            'last_scan': None,
            'stats': {
                'videos_found': 0,
                'subtitles_downloaded': 0,
                'failed_downloads': 0
            }
        }
    
    def save_config(self):
        """Guardar configuración"""
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
        except Exception as e:
            log_error(f"Error guardando config: {e}")
    
    def normalize_movie_title(self, filename):
        """Normalizar nombre de archivo para extraer título y año de película"""
        # Remover extensión
        name = Path(filename).stem
        
        # Patrones comunes a remover
        patterns_to_remove = [
            r'\b\d{4}\b',  # Año
            r'\b(1080p|720p|480p|2160p|4K)\b',  # Calidades
            r'\b(BluRay|BRRip|WEBRip|DVDRip|HDRip|CAMRip|TS|TC)\b',  # Fuentes
            r'\b(x264|x265|H\.264|H\.265|HEVC|AVC)\b',  # Codecs
            r'\b(AAC|AC3|DTS|MP3|5\.1|7\.1|Atmos)\b',  # Audio
            r'\b(YTS|YIFY|YTS\.MX|RARBG|FGT|EZTV|PSA)\b',  # Grupos
            r'\[(.*?)\]',  # Contenido entre corchetes
            r'\((.*?)\)',  # Contenido entre paréntesis (excepto año)
            r'\b(DIRECTORS?\.CUT|DIRECTOR\.CUT|EXTENDED|UNRATED|REMASTERED|SPECIAL\.EDITION)\b',  # Versiones especiales
            r'\b(MULTI|DUAL|SPANISH|LATINO|ENGLISH)\b',  # Idiomas
            r'[-._]',  # Separadores
        ]
        
        # Extraer año primero
        year_match = re.search(r'\b(19\d{2}|20\d{2})\b', name)
        year = year_match.group(1) if year_match else None
        
        # Limpiar título
        clean_name = name
        for pattern in patterns_to_remove:
            clean_name = re.sub(pattern, ' ', clean_name, flags=re.IGNORECASE)
        
        # Limpiar espacios múltiples y strip
        clean_name = re.sub(r'\s+', ' ', clean_name).strip()
        
        # Si el título está muy vacío, usar nombre original parcialmente limpio
        if len(clean_name) < 3:
            clean_name = re.sub(r'[._-]', ' ', Path(filename).stem)
            clean_name = re.sub(r'\s+', ' ', clean_name).strip()
        
        return {
            'title': clean_name,
            'year': year,
            'original_filename': filename
        }
    
    def scan_for_videos(self):
        """Escanear directorios en busca de videos nuevos"""
        videos_found = []
        
        for video_dir in self.video_dirs:
            if not video_dir.exists():
                log_error(f"Directorio no existe: {video_dir}")
                continue
            
            log_info(f"🔍 Escaneando: {video_dir}")
            
            # 1. Buscar archivos sueltos MP4/MKV en el directorio base
            for video_file in video_dir.iterdir():
                if video_file.is_file() and video_file.suffix.lower() in self.video_extensions:
                    video_key = str(video_file.relative_to(video_dir.parent))
                    
                    # Verificar si ya fue procesado
                    if video_key in self.config['processed_videos']:
                        continue
                    
                    # Verificar si ya tiene subtítulo
                    subtitle_path = video_file.with_suffix('.srt')
                    if subtitle_path.exists():
                        log_info(f"⏭️ {video_file.name} ya tiene subtítulo")
                        self.config['processed_videos'][video_key] = {
                            'processed_date': datetime.now().isoformat(),
                            'status': 'already_has_subtitle',
                            'type': 'loose_file'
                        }
                        continue
                    
                    movie_info = self.normalize_movie_title(video_file.name)
                    
                    videos_found.append({
                        'video_path': video_file,
                        'subtitle_path': subtitle_path,
                        'video_key': video_key,
                        'type': 'loose_file',
                        'source_dir': video_dir.name,
                        **movie_info
                    })
                    
                    log_info(f"📹 Archivo suelto encontrado: {movie_info['title']} ({movie_info['year'] or 'Sin año'})")
            
            # 2. Buscar subcarpetas con videos
            for subfolder in video_dir.iterdir():
                if not subfolder.is_dir():
                    continue
                
                # Buscar video en la subcarpeta
                video_files = []
                for ext in self.video_extensions:
                    video_files.extend(list(subfolder.glob(f"*{ext}")))
                
                if not video_files:
                    continue
                
                # Tomar el primer video encontrado
                video_file = video_files[0]
                video_key = str(video_file.relative_to(video_dir.parent))
                
                # Verificar si ya fue procesado
                if video_key in self.config['processed_videos']:
                    continue
                
                # Verificar si ya tiene subtítulo
                subtitle_path = video_file.with_suffix('.srt')
                if subtitle_path.exists():
                    log_info(f"⏭️ {video_file.name} ya tiene subtítulo")
                    self.config['processed_videos'][video_key] = {
                        'processed_date': datetime.now().isoformat(),
                        'status': 'already_has_subtitle',
                        'type': 'subfolder'
                    }
                    continue
                
                # Normalizar usando el nombre de la carpeta (suele ser más limpio)
                movie_info = self.normalize_movie_title(subfolder.name)
                
                videos_found.append({
                    'video_path': video_file,
                    'subtitle_path': subtitle_path,
                    'video_key': video_key,
                    'type': 'subfolder',
                    'source_dir': video_dir.name,
                    'folder_name': subfolder.name,
                    **movie_info
                })
                
                log_info(f"📁 Subcarpeta encontrada: {movie_info['title']} ({movie_info['year'] or 'Sin año'})")
        
        return videos_found
    
    def search_subdivx(self, title, year=None):
        """Buscar subtítulos en Subdivx"""
        # Construir query de búsqueda
        if year:
            search_query = f"{title} {year}"
        else:
            search_query = title
        
        params = {
            'accion': '5',
            'masdesc': '',
            'subtitulos': '1',
            'realiza_b': '1',
            'buscar': search_query
        }
        
        try:
            log_info(f"🔍 Buscando en Subdivx: {search_query}")
            response = self.session.get(self.search_url, params=params, timeout=15)
            response.raise_for_status()
            return response.text
        except requests.RequestException as e:
            log_error(f"Error en búsqueda: {e}")
            return None
    
    def parse_subdivx_results(self, html_content):
        """Parsear resultados de Subdivx"""
        soup = BeautifulSoup(html_content, 'html.parser')
        subtitles = []
        
        # Buscar contenedores de subtítulos
        subtitle_containers = soup.find_all('div', {'id': re.compile(r'menu_detalle_buscador\d+')})
        
        for container in subtitle_containers:
            try:
                # Extraer título
                title_link = container.find('a', class_='titulo_menu_izq')
                if not title_link:
                    continue
                
                title = title_link.get_text().strip()
                
                # Extraer descripción
                desc_div = container.find('div', {'id': re.compile(r'buscador_detalle_sub\d+')})
                description = desc_div.get_text().strip() if desc_div else ""
                
                # Extraer enlace de descarga
                download_link = container.find('a', href=re.compile(r'bajar\.php'))
                if not download_link:
                    continue
                
                download_url = self.base_url + "/" + download_link['href']
                
                # Extraer usuario
                user_elem = container.find('a', class_='link1')
                user = user_elem.get_text().strip() if user_elem else ""
                
                # Extraer información adicional (descargas, rating)
                stats_text = container.get_text()
                downloads_match = re.search(r'(\d+)\s*descarga', stats_text)
                downloads = int(downloads_match.group(1)) if downloads_match else 0
                
                # Extraer calificación (estrellas)
                stars = len(container.find_all('img', src=re.compile(r'star\.gif')))
                
                subtitles.append({
                    'title': title,
                    'description': description,
                    'download_url': download_url,
                    'user': user,
                    'downloads': downloads,
                    'rating': stars
                })
                
            except Exception as e:
                log_warning(f"Error parseando resultado: {e}")
                continue
        
        return subtitles
    
    def find_best_subtitle(self, subtitles, video_info):
        """Encontrar el mejor subtítulo basado en criterios específicos"""
        if not subtitles:
            return None
        
        scored_subs = []
        
        for sub in subtitles:
            score = 0
            title_desc = f"{sub['title']} {sub['description']}".lower()
            
            # Prioridad máxima para TaMaBin
            if 'tamabin' in sub['user'].lower():
                score += 100
                log_info(f"✅ Subtítulo de TaMaBin encontrado")
            
            # Buscar menciones de YTS/YIFY (para archivos de yify)
            if video_info['source_dir'] == 'yify':
                yts_keywords = ['yts', 'yts.mx', 'yify']
                if any(keyword in title_desc for keyword in yts_keywords):
                    score += 50
                    log_info(f"✅ Menciona YTS (carpeta yify)")
            
            # Verificar año si está disponible
            if video_info['year'] and video_info['year'] in title_desc:
                score += 30
                log_info(f"✅ Año coincide: {video_info['year']}")
            
            # Verificar título (coincidencia parcial)
            title_words = video_info['title'].lower().split()
            matching_words = sum(1 for word in title_words if word in title_desc and len(word) > 3)
            score += matching_words * 10
            
            # Puntos por popularidad
            score += min(sub['downloads'] / 100, 10)
            
            # Puntos por calificación
            score += sub['rating'] * 2
            
            # Verificar que sea en español/latino
            spanish_keywords = ['español', 'latino', 'spanish', 'spa', 'castellano']
            if any(lang in title_desc for lang in spanish_keywords):
                score += 15
            else:
                score -= 20  # Penalizar si no es español
            
            sub['match_score'] = score
            scored_subs.append(sub)
            
            log_info(f"📊 {sub['user']}: {score:.1f} puntos")
        
        # Ordenar por score y retornar el mejor
        best = max(scored_subs, key=lambda x: x['match_score'])
        log_info(f"🏆 Mejor match: {best['user']} ({best['match_score']:.1f} puntos)")
        
        return best if best['match_score'] > 10 else None
    
    def download_and_extract_subtitle(self, subtitle_url, output_path):
        """Descargar y extraer subtítulo"""
        try:
            log_info(f"⬇️ Descargando subtítulo...")
            
            response = self.session.get(subtitle_url, timeout=30)
            response.raise_for_status()
            
            # Verificar tipo de contenido
            content_type = response.headers.get('content-type', '').lower()
            
            if 'zip' in content_type:
                return self.extract_from_zip(response.content, output_path)
            elif 'rar' in content_type:
                return self.extract_from_rar(response.content, output_path)
            elif 'text' in content_type or response.content.startswith(b'1\r\n'):
                # Archivo SRT directo
                with open(output_path, 'wb') as f:
                    f.write(response.content)
                log_info(f"✅ SRT directo guardado: {output_path.name}")
                return True
            else:
                # Intentar como ZIP por defecto
                return self.extract_from_zip(response.content, output_path)
                
        except Exception as e:
            log_error(f"❌ Error descargando/extrayendo subtítulo: {e}")
            return False
    
    def extract_from_zip(self, zip_content, output_path):
        """Extraer SRT desde ZIP"""
        try:
            import io
            zip_buffer = io.BytesIO(zip_content)
            
            with zipfile.ZipFile(zip_buffer, 'r') as zip_ref:
                # Buscar archivos SRT
                srt_files = [f for f in zip_ref.namelist() 
                           if f.lower().endswith('.srt') and not f.startswith('__MACOSX')]
                
                if srt_files:
                    # Tomar el primer SRT válido
                    srt_content = zip_ref.read(srt_files[0])
                    
                    with open(output_path, 'wb') as f:
                        f.write(srt_content)
                    
                    log_info(f"✅ SRT extraído de ZIP: {output_path.name}")
                    return True
                else:
                    log_warning("❌ No se encontró archivo SRT válido en ZIP")
                    return False
                    
        except Exception as e:
            log_error(f"❌ Error extrayendo ZIP: {e}")
            return False
    
    def extract_from_rar(self, rar_content, output_path):
        """Extraer SRT desde RAR"""
        try:
            # Crear archivo temporal para el RAR
            with tempfile.NamedTemporaryFile(suffix='.rar', delete=False) as tmp_file:
                tmp_file.write(rar_content)
                tmp_path = tmp_file.name
            
            log_info(f"📁 Archivo RAR temporal: {tmp_path}")
            
            try:
                with rarfile.RarFile(tmp_path, 'r') as rar_ref:
                    file_list = rar_ref.namelist()
                    log_info(f"📁 Archivos en RAR: {file_list}")
                    
                    # Buscar archivos SRT
                    srt_files = [f for f in file_list if f.lower().endswith('.srt')]
                    
                    log_info(f"📄 Archivos SRT encontrados: {srt_files}")
                    
                    if srt_files:
                        # Tomar el primer SRT
                        chosen_srt = srt_files[0]
                        log_info(f"📝 Extrayendo: {chosen_srt}")
                        
                        srt_content = rar_ref.read(chosen_srt)
                        
                        with open(output_path, 'wb') as f:
                            f.write(srt_content)
                        
                        log_info(f"✅ SRT extraído de RAR: {output_path.name}")
                        log_info(f"📊 Tamaño archivo SRT: {len(srt_content)} bytes")
                        return True
                    else:
                        log_warning(f"❌ No se encontró archivo SRT en RAR")
                        log_info(f"🔍 Archivos disponibles: {file_list}")
                        return False
                        
            finally:
                try:
                    os.unlink(tmp_path)  # Limpiar archivo temporal
                    log_info(f"🧹 Archivo temporal eliminado")
                except:
                    log_warning(f"⚠️ No se pudo eliminar archivo temporal: {tmp_path}")
                
        except rarfile.RarCannotExec as e:
            log_error(f"❌ No se puede ejecutar unrar: {e}")
            log_error("💡 Asegúrate de tener unrar instalado y en PATH")
            return False
        except Exception as e:
            log_error(f"❌ Error extrayendo RAR: {e}")
            import traceback
            log_error(f"🐛 Traceback: {traceback.format_exc()}")
            return False 
    
    def process_video(self, video_info):
        """Procesar un video completo"""
        log_info(f"🎬 Procesando: {video_info['title']} ({video_info.get('year', 'Sin año')})")
        log_info(f"📁 Tipo: {video_info['type']} en {video_info['source_dir']}")
        
        try:
            # Buscar en Subdivx
            html = self.search_subdivx(video_info['title'], video_info.get('year'))
            if not html:
                raise Exception("No se pudo realizar búsqueda")
            
            # Parsear resultados
            subtitles = self.parse_subdivx_results(html)
            log_info(f"📋 Encontrados {len(subtitles)} subtítulos")
            
            if not subtitles:
                raise Exception("No se encontraron subtítulos")
            
            # Encontrar el mejor subtítulo
            best_subtitle = self.find_best_subtitle(subtitles, video_info)
            if not best_subtitle:
                raise Exception("No se encontró subtítulo compatible")
            
            # Descargar y extraer subtítulo
            success = self.download_and_extract_subtitle(
                best_subtitle['download_url'], 
                video_info['subtitle_path']
            )
            
            # Registrar resultado
            status = 'success' if success else 'download_failed'
            self.config['processed_videos'][video_info['video_key']] = {
                'processed_date': datetime.now().isoformat(),
                'status': status,
                'type': video_info['type'],
                'source_dir': video_info['source_dir'],
                'movie_info': {
                    'title': video_info['title'],
                    'year': video_info.get('year'),
                    'original_filename': video_info['original_filename']
                },
                'subtitle_info': {
                    'user': best_subtitle['user'],
                    'downloads': best_subtitle['downloads'],
                    'score': best_subtitle['match_score']
                } if success else None
            }
            
            if success:
                self.config['stats']['subtitles_downloaded'] += 1
                log_info(f"🎉 ¡Subtítulo descargado exitosamente!")
                log_info(f"💾 Guardado en: {video_info['subtitle_path']}")
            else:
                self.config['stats']['failed_downloads'] += 1
                log_error(f"❌ Falló la descarga del subtítulo")
            
            return success
            
        except Exception as e:
            log_error(f"❌ Error procesando {video_info['title']}: {e}")
            
            # Registrar fallo
            self.config['processed_videos'][video_info['video_key']] = {
                'processed_date': datetime.now().isoformat(),
                'status': 'failed',
                'type': video_info['type'],
                'source_dir': video_info['source_dir'],
                'error': str(e)
            }
            
            self.config['stats']['failed_downloads'] += 1
            return False
    
    def run_scan(self):
        """Ejecutar escaneo completo"""
        log_info("🔍 Iniciando escaneo de nuevos videos...")
        
        # Buscar nuevos videos
        new_videos = self.scan_for_videos()
        
        if not new_videos:
            log_info("ℹ️ No se encontraron videos nuevos sin subtítulos")
            self.config['last_scan'] = datetime.now().isoformat()
            self.save_config()
            return
        
        log_info(f"🎬 Encontrados {len(new_videos)} videos nuevos")
        self.config['stats']['videos_found'] += len(new_videos)
        
        # Procesar cada video
        success_count = 0
        for video in new_videos:
            if self.process_video(video):
                success_count += 1
            time.sleep(2)  # Pausa entre descargas para no saturar el servidor
        
        # Actualizar configuración
        self.config['last_scan'] = datetime.now().isoformat()
        self.save_config()
        
        # Resumen
        log_info(f"📊 Resumen del escaneo:")
        log_info(f"   - Videos encontrados: {len(new_videos)}")
        log_info(f"   - Subtítulos descargados: {success_count}")
        log_info(f"   - Fallos: {len(new_videos) - success_count}")

def main():
    import argparse
    
    parser = argparse.ArgumentParser(description='Monitor automático de subtítulos para videos')
    parser.add_argument('video_dirs', nargs='+', help='Directorios de videos a monitorear')
    parser.add_argument('--run-once', action='store_true', help='Ejecutar una vez y salir')
    parser.add_argument('--schedule-time', default='14:00', help='Hora diaria para ejecutar (formato HH:MM)')
    parser.add_argument('--test-search', help='Probar búsqueda con título específico (ej: "Inception 2010")')
    parser.add_argument('--debug', action='store_true', help='Modo debug extra verbose')
    
    args = parser.parse_args()
    
    # Crear monitor
    monitor = VideoSubtitleMonitor(args.video_dirs)
    
    # Si es modo test de búsqueda
    if args.test_search:
        log_info(f"🧪 MODO TEST - Probando búsqueda: {args.test_search}")
        parts = args.test_search.split()
        title = " ".join(parts[:-1]) if len(parts) > 1 and parts[-1].isdigit() else args.test_search
        year = parts[-1] if len(parts) > 1 and parts[-1].isdigit() else None
        
        log_info(f"📝 Título: {title}")
        log_info(f"📅 Año: {year}")
        
        # Realizar búsqueda
        html = monitor.search_subdivx(title, year)
        if html:
            subtitles = monitor.parse_subdivx_results(html)
            log_info(f"🎯 Se encontraron {len(subtitles)} subtítulos")
            
            if subtitles:
                # Mostrar información de todos los subtítulos
                for i, sub in enumerate(subtitles, 1):
                    log_info(f"\n📋 Subtítulo {i}:")
                    log_info(f"   📝 Título: {sub['title']}")
                    log_info(f"   👤 Usuario: {sub['user']}")
                    log_info(f"   📊 Descargas: {sub['downloads']}")
                    log_info(f"   ⭐ Rating: {sub['rating']}")
                    log_info(f"   🔗 URL: {sub['download_url']}")
                    log_info(f"   📄 Descripción: {sub['description'][:100]}...")
                
                # Probar selección del mejor
                video_info = {
                    'title': title,
                    'year': year,
                    'source_dir': 'test'
                }
                best = monitor.find_best_subtitle(subtitles, video_info)
                if best:
                    log_info(f"\n🏆 MEJOR SELECCIONADO:")
                    log_info(f"   👤 Usuario: {best['user']}")
                    log_info(f"   📊 Score: {best['match_score']}")
                    log_info(f"   🔗 URL: {best['download_url']}")
            else:
                log_warning("❌ No se pudieron parsear subtítulos")
        else:
            log_error("❌ No se pudo realizar la búsqueda")
        return
    
    if args.run_once:
        # Ejecutar una vez
        monitor.run_scan()
    else:
        # Ejecutar según programación
        log_info(f"🕐 Programando escaneo diario a las {args.schedule_time}")
        log_info(f"📁 Monitoreando directorios: {', '.join(args.video_dirs)}")
        schedule.every().day.at(args.schedule_time).do(monitor.run_scan)
        
        # Ejecutar inmediatamente la primera vez
        monitor.run_scan()
        
        # Mantener el programa corriendo
        while True:
            schedule.run_pending()
            time.sleep(60)

if __name__ == "__main__":
    main()