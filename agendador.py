import os
import datetime
import time
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# --- CONFIGURAÇÕES ---
ID_DA_SUA_AGENDA = 'fundaluminiorh@gmail.com' # <--- COLOQUE SEU EMAIL AQUI
URL_PLANILHA = 'https://docs.google.com/spreadsheets/d/1ieSBfZ0xewrYHIu0YbJ6lmsgzzZ4DwhhlWPYEeujQq0/edit?usp=sharing'
NOME_ABA = 'CADASTRO DE CANDIDATOS'
TEMPO_DE_ESPERA = 60 

# --- COLUNAS ---
COLUNA_STATUS = 'STATUS'
COLUNA_NOME = 'NOME'
COLUNA_CARGO = 'VAGA'
COLUNA_DATA = 'DATA DA ENTREVISTA' 
COLUNA_CONTROLE = 'AGENDAMENTO_FEITO' 
COLUNA_ID_EVENTO = 'ID_EVENTO' 

# --- PREPARAÇÃO ---
diretorio_atual = os.path.dirname(os.path.abspath(__file__))
caminho_json = os.path.join(diretorio_atual, 'credentials.json')

ESCOPOS = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/calendar'
]

def conectar_servicos():
    creds = Credentials.from_service_account_file(caminho_json, scopes=ESCOPOS)
    client_sheets = gspread.authorize(creds)
    service_calendar = build('calendar', 'v3', credentials=creds)
    return client_sheets, service_calendar

def formatar_titulo(nome, cargo):
    c = cargo if cargo else "Candidato"
    return f"Entrevista - {nome} ({c})"

def deletar_evento_antigo(service, event_id):
    if not event_id: return True
    try:
        service.events().delete(calendarId=ID_DA_SUA_AGENDA, eventId=event_id).execute()
        print(f"🗑️ Evento antigo excluído (ID: {event_id})")
        return True
    except HttpError as e:
        if e.resp.status in [404, 410]: return True
        print(f"❌ Erro ao excluir: {e}")
        return False

def criar_evento(service, data_inicio, titulo, observacao=""):
    """Cria evento com observação na descrição."""
    data_fim = data_inicio + datetime.timedelta(minutes=15)
    
    # Monta a descrição
    descricao = 'Agendamento automático via Planilha.'
    if observacao:
        descricao += f'\n\n📢 TIPO/LOCAL: {observacao.upper()}'

    evento = {
        'summary': titulo,
        'description': descricao,
        'start': {'dateTime': data_inicio.isoformat(), 'timeZone': 'America/Sao_Paulo'},
        'end': {'dateTime': data_fim.isoformat(), 'timeZone': 'America/Sao_Paulo'},
    }
    try:
        evento_criado = service.events().insert(calendarId=ID_DA_SUA_AGENDA, body=evento).execute()
        return evento_criado.get('id')
    except Exception as e:
        print(f"❌ Erro API Calendar: {e}")
        return None

def processar_agendamentos():
    print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] Verificando atualizações...")
    
    try:
        client_sheets, service_calendar = conectar_servicos()
        sheet = client_sheets.open_by_url(URL_PLANILHA)
        try: worksheet = sheet.worksheet(NOME_ABA)
        except: worksheet = sheet.get_worksheet(0)

        dados = worksheet.get_all_records()
        if not dados: return

        df = pd.DataFrame(dados)
        df.columns = df.columns.str.strip()

        # Verifica colunas
        for col in [COLUNA_STATUS, COLUNA_DATA]:
            if col not in df.columns:
                print(f"Erro: Coluna '{col}' não encontrada.")
                return

        if COLUNA_CONTROLE not in df.columns or COLUNA_ID_EVENTO not in df.columns:
            print(f"⚠️ Crie as colunas '{COLUNA_CONTROLE}' e '{COLUNA_ID_EVENTO}' na planilha!")
            return

        proximos_horarios = {}

        for i, row in df.iterrows():
            numero_linha = i + 2 
            status = str(row.get(COLUNA_STATUS, '')).upper()
            
            if status == 'AGENDADO':
                nome = row.get(COLUNA_NOME, 'Sem Nome')
                raw_data = str(row.get(COLUNA_DATA, '')).strip() # Texto cru da planilha
                
                if not raw_data: continue

                # --- NOVA LÓGICA DE PARSE (QUEBRA O TEXTO) ---
                obs_extra = ""
                data_limpa = raw_data
                
                # Se tiver hífen, vamos tentar separar Data, Hora e Observação
                # Ex: "09/02/2026 - 17:00 - Online" vira ['09/02/2026 ', ' 17:00 ', ' Online']
                partes = raw_data.split('-')
                
                # Remove espaços em branco das partes
                partes = [p.strip() for p in partes if p.strip()]

                try:
                    # Tenta pegar Data (parte 0) e Hora (parte 1)
                    if len(partes) >= 2:
                        # Reconstrói apenas "DD/MM/YYYY - HH:MM"
                        data_limpa = f"{partes[0]} - {partes[1]}"
                        
                        # Se tiver uma terceira parte (parte 2), é a observação (Online)
                        if len(partes) > 2:
                            obs_extra = partes[2] 
                    
                    data_base = datetime.datetime.strptime(data_limpa, '%d/%m/%Y - %H:%M')
                
                except ValueError:
                    print(f"⚠️ Linha {numero_linha}: Data inválida ({raw_data}). Use: DD/MM/AAAA - HH:MM")
                    continue

                # --- FIM DA LÓGICA DE PARSE ---

                # Gerencia conflitos (15 min)
                if data_base in proximos_horarios:
                    horario_real = proximos_horarios[data_base]
                else:
                    horario_real = data_base
                
                proximos_horarios[data_base] = horario_real + datetime.timedelta(minutes=15)
                texto_horario_real = horario_real.strftime('%d/%m/%Y - %H:%M')

                # Verifica se precisa atualizar
                ultimo_gravado = str(row.get(COLUNA_CONTROLE, '')).strip()
                id_evento = str(row.get(COLUNA_ID_EVENTO, '')).strip()
                
                precisa_novo = False

                # Se não tem ID, é novo
                if not id_evento:
                    print(f"🆕 Novo: {nome}")
                    precisa_novo = True
                
                # Se o horário mudou OU se a observação mudou (opcional, mas bom ter)
                # Comparação simples: se o horário calculado agora é diferente do gravado
                elif texto_horario_real != ultimo_gravado:
                    print(f"🔄 Atualizando {nome}...")
                    deletar_evento_antigo(service_calendar, id_evento)
                    precisa_novo = True

                if precisa_novo:
                    titulo = formatar_titulo(nome, row.get(COLUNA_CARGO, ''))
                    # Passamos a obs_extra para a função
                    novo_id = criar_evento(service_calendar, horario_real, titulo, obs_extra)
                    
                    if novo_id:
                        print(f"✅ Sucesso: {texto_horario_real} {f'({obs_extra})' if obs_extra else ''}")
                        
                        # Atualiza planilha
                        idx_ctrl = df.columns.get_loc(COLUNA_CONTROLE) + 1
                        idx_id = df.columns.get_loc(COLUNA_ID_EVENTO) + 1
                        
                        # Salva apenas a Data/Hora limpa na coluna de controle para comparação futura
                        worksheet.update_cell(numero_linha, idx_ctrl, texto_horario_real)
                        worksheet.update_cell(numero_linha, idx_id, novo_id)
                        time.sleep(1.5)

    except Exception as e:
        print(f"Erro no ciclo: {e}")

# ... (todo o código anterior continua igual) ...

if __name__ == '__main__':
    print("🤖 ROBÔ INICIADO PELO GITHUB ACTIONS.")
    
    # Executa UMA vez e encerra. O GitHub chamará de novo depois.
    processar_agendamentos()
    
    print("✅ Fim da execução.")