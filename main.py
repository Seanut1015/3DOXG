import asyncio
import json
import random
import uuid
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

app = FastAPI()

FRONTEND_DIR = Path("3DOXG/frontend")  # 請確保此路徑正確

# --- 遊戲邏輯類別 (封裝在 Room 內) ---


class GameLogic:
    def __init__(self):
        self.board = np.zeros((4, 4, 4), dtype=int)
        self.turn = 1
        self.winner = None
        self.game_started = False  # 這裡指棋盤邏輯是否開始
        self.reset_votes = set()

    def check_win(self):
        # (保留原本的勝負判斷邏輯，為節省篇幅省略，請使用原本的代碼)
        # ... 請複製原本的 check_win 代碼 ...
        for i in range(4):
            for j in range(4):
                if abs(self.board[i, j, :].sum()) == 4:
                    return self.board[i, j, 0]
                if abs(self.board[i, :, j].sum()) == 4:
                    return self.board[i, 0, j]
                if abs(self.board[:, i, j].sum()) == 4:
                    return self.board[0, i, j]
        for i in range(4):
            if abs(np.diag(self.board[i, :, :]).sum()) == 4:
                return self.board[i, 0, 0]
            if abs(np.diag(np.fliplr(self.board[i, :, :])).sum()) == 4:
                return self.board[i, 0, 3]
            if abs(np.diag(self.board[:, i, :]).sum()) == 4:
                return self.board[0, i, 0]
            if abs(np.diag(np.fliplr(self.board[:, i, :])).sum()) == 4:
                return self.board[0, i, 3]
            if abs(np.diag(self.board[:, :, i]).sum()) == 4:
                return self.board[0, 0, i]
            if abs(np.diag(np.fliplr(self.board[:, :, i])).sum()) == 4:
                return self.board[0, 3, i]
        if abs(sum(self.board[i, i, i] for i in range(4))) == 4:
            return self.board[0, 0, 0]
        if abs(sum(self.board[i, i, 3 - i] for i in range(4))) == 4:
            return self.board[0, 0, 3]
        if abs(sum(self.board[i, 3 - i, i] for i in range(4))) == 4:
            return self.board[0, 3, 0]
        if abs(sum(self.board[3 - i, i, i] for i in range(4))) == 4:
            return self.board[3, 0, 0]
        return 0

    def make_move(self, x, y, z, player_number):
        if self.turn != player_number:
            return False
        if self.board[x, y, z] == 0 and not self.winner:
            self.board[x, y, z] = 1 if self.turn == 1 else -1
            win_check = self.check_win()
            if win_check != 0:
                self.winner = self.turn
            elif np.count_nonzero(self.board) == 64:
                self.winner = "Tie"
            self.turn = 2 if self.turn == 1 else 1
            return True
        return False

# --- 房間管理 ---


class Room:
    def __init__(self, room_id, host_id):
        self.room_id = room_id
        self.host_id = host_id
        # player_id -> {ws, name, number, color}
        self.players: Dict[str, dict] = {}
        self.game = GameLogic()
        self.is_playing = False  # 是否已按下開始遊戲

    async def broadcast(self, message: dict):
        for p in self.players.values():
            try:
                await p['ws'].send_json(message)
            except:
                pass

    def get_state(self, player_id=None):
        # 轉換玩家顏色格式
        player_colors = {p['number']: p['color']
                         for p in self.players.values() if 'number' in p}
        chosen = [p['color'] for p in self.players.values() if p.get('color')]

        state = {
            "type": "GAME_STATE",
            "room_id": self.room_id,
            "is_host": player_id == self.host_id if player_id else False,
            "is_playing": self.is_playing,
            "game_started": self.game.game_started,  # 邏輯層面的開始 (選完顏色後)
            "players_info": [{"name": p['name'], "id": pid} for pid, p in self.players.items()],
            "board": self.game.board.tolist(),
            "turn": self.game.turn,
            "winner": self.game.winner,
            "player_count": len(self.players),
            "player_colors": player_colors,
            "chosen_colors": chosen,
            "reset_votes_count": len(self.game.reset_votes)
        }
        if player_id and player_id in self.players:
            state["your_player_number"] = self.players[player_id].get('number')
        return state


# --- 全局狀態 ---
rooms: Dict[str, Room] = {}
connected_players: Dict[str, WebSocket] = {}  # player_id -> ws


@app.get("/")
async def read_root(): return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/{filename}")
async def read_file(filename: str):
    file_path = FRONTEND_DIR / filename
    if file_path.exists() and file_path.is_file():
        return FileResponse(file_path)
    return Response(status_code=404)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    player_id = None
    current_room_id = None

    try:
        while True:
            data = await websocket.receive_json()
            action = data.get("type")

            # 1. 登入 (設定 ID)
            if action == "LOGIN":
                pid = data.get("player_id")
                if not pid:
                    await websocket.send_json({"type": "ERROR", "message": "ID cannot be empty"})
                    continue
                if pid in connected_players:
                    await websocket.send_json({"type": "ERROR", "message": "ID already taken"})
                    continue

                player_id = pid
                connected_players[player_id] = websocket
                await websocket.send_json({"type": "LOGIN_SUCCESS", "player_id": player_id})
                # 推送房間列表
                await send_room_list(websocket)

            # 2. 獲取房間列表
            elif action == "GET_ROOMS":
                await send_room_list(websocket)

            # 3. 建立房間
            # 3. 建立房間
            elif action == "CREATE_ROOM":
                room_id = str(uuid.uuid4())[:6].upper()
                new_room = Room(room_id, player_id)
                # 自動加入
                new_room.players[player_id] = {
                    'ws': websocket, 'name': player_id, 'number': 1, 'color': None}
                rooms[room_id] = new_room
                current_room_id = room_id

                # --- 修改這裡：使用 broadcast_game_state 確保 is_host 正確 ---
                await broadcast_game_state(new_room)
                # 原本是: await new_room.broadcast(new_room.get_state())

                await broadcast_room_list_to_lobby()

            # 4. 加入房間
            # 4. 加入房間
            elif action == "JOIN_ROOM":
                target_id = data.get("room_id")
                if target_id not in rooms:
                    await websocket.send_json({"type": "ERROR", "message": "Room not found"})
                    continue

                room = rooms[target_id]
                if len(room.players) >= 2:
                    await websocket.send_json({"type": "ERROR", "message": "Room is full"})
                    continue

                # 加入成功
                current_room_id = target_id
                existing_nums = [p['number']
                                 for p in room.players.values() if 'number' in p]
                p_num = 1 if 1 not in existing_nums else 2
                room.players[player_id] = {
                    'ws': websocket, 'name': player_id, 'number': p_num, 'color': None}

                # --- 修改這裡：使用 broadcast_game_state 確保雙方都收到正確的 is_host 狀態 ---
                await broadcast_game_state(room)
                # 原本是: await room.broadcast(room.get_state())

                await broadcast_room_list_to_lobby()

            # 5. 離開房間
            elif action == "LEAVE_ROOM":
                if current_room_id and current_room_id in rooms:
                    await handle_leave_room(current_room_id, player_id)
                    current_room_id = None
                    await send_room_list(websocket)

            # 6. 房主開始遊戲
            elif action == "START_GAME":
                if current_room_id in rooms:
                    room = rooms[current_room_id]
                    if room.host_id == player_id and len(room.players) == 2:
                        room.is_playing = True
                        # --- 修改這裡 ---
                        await broadcast_game_state(room)
                        # 原本是: await room.broadcast(room.get_state())

            # --- 遊戲內操作 ---
            elif current_room_id in rooms:
                room = rooms[current_room_id]
                player_data = room.players.get(player_id)

                if not player_data:
                    continue

                if action == "SELECT_COLOR":
                    color = data.get("color")
                    chosen = [p['color'] for p in room.players.values()]
                    if color not in chosen:
                        player_data['color'] = color
                        # 如果兩人都選了顏色，開始棋盤邏輯
                        active_colors = [p['color']
                                         for p in room.players.values() if p['color']]
                        if len(active_colors) == 2:
                            room.game.turn = random.choice([1, 2])
                            room.game.game_started = True
                    await broadcast_game_state(room)

                elif action == "MOVE":
                    move = data.get("move")
                    room.game.make_move(
                        move['x'], move['y'], move['z'], player_data['number'])
                    await broadcast_game_state(room)

                elif action == "RESET":
                    room.game.reset_votes.add(player_data['number'])
                    if len(room.players) == 2 and len(room.game.reset_votes) == 2:
                        # Soft Reset
                        room.game.board = np.zeros((4, 4, 4), dtype=int)
                        room.game.turn = random.choice([1, 2])
                        room.game.winner = None
                        room.game.reset_votes.clear()
                        # 保持 game_started 為 True，因為已經選過顏色
                    await broadcast_game_state(room)

    except WebSocketDisconnect:
        if player_id in connected_players:
            del connected_players[player_id]
        if current_room_id:
            await handle_leave_room(current_room_id, player_id)


async def send_room_list(ws):
    # 只顯示未滿的房間
    available_rooms = [
        {"id": rid, "host": r.players[r.host_id]
            ['name'], "count": len(r.players)}
        for rid, r in rooms.items() if len(r.players) < 2 and not r.is_playing
    ]
    await ws.send_json({"type": "ROOM_LIST", "rooms": available_rooms})


async def broadcast_room_list_to_lobby():
    # 廣播給所有不在房間內的人
    for pid, ws in connected_players.items():
        # 簡單實作：這裡全部廣播，前端自己過濾是否在房間內
        # 優化：可以追蹤誰在大廳
        await send_room_list(ws)


async def handle_leave_room(room_id, player_id):
    if room_id not in rooms:
        return
    room = rooms[room_id]

    if player_id in room.players:
        del room.players[player_id]

    # 如果房間沒人了，刪除房間
    if len(room.players) == 0:
        del rooms[room_id]
    else:
        # 如果房主離開了，轉移房主或解散 (這裡簡單做：轉移給剩下的人)
        if player_id == room.host_id:
            room.host_id = list(room.players.keys())[0]

        # 重置遊戲狀態 (有人離開就完全重置遊戲邏輯)
        room.game = GameLogic()
        room.is_playing = False
        for p in room.players.values():
            p['color'] = None

        await room.broadcast(room.get_state())

    await broadcast_room_list_to_lobby()


async def broadcast_game_state(room):
    for pid, p_data in room.players.items():
        state = room.get_state(pid)
        try:
            await p_data['ws'].send_json(state)
        except:
            pass
