import argparse
from collections import deque
import json
import math
import os
import random
import socket
import time
import threading
import tkinter as tk


# -----------------------------
# GAME SETTINGS
# -----------------------------

WIDTH = 700
HEIGHT = 500

PLAYER_SIZE = 30
COIN_SIZE = 20
ENEMY_SIZE = 30

PLAYER_SPEED = 20
ENEMY_SPEED = 5

MAX_LEVEL = 4

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 65432

BACKGROUND_COLOR = "white"


# -----------------------------
# HIGH SCORE TRACKER (OOP)
# -----------------------------

class HighScoreTracker:

    def __init__(self, filename="highscore.json"):
        self.filename = filename

    def load(self):
        if os.path.exists(self.filename):
            try:
                with open(self.filename, "r") as f:
                    return json.load(f).get("high_score", 0)
            except (json.JSONDecodeError, IOError):
                return 0
        return 0

    def save(self, score):
        with open(self.filename, "w") as f:
            json.dump({"high_score": score}, f, indent=4)


# -----------------------------
# RECURSION
# -----------------------------

def calculate_bonus(difficulty):

    if difficulty <= 1:
        return 1

    return 2 + calculate_bonus(difficulty - 1)


# -----------------------------
# NETWORKING / TCP SERVER
# -----------------------------

class GameTelemetryServer:

    def __init__(self, host=SERVER_HOST, port=SERVER_PORT):
        self.host = host
        self.port = port
        self.event_log = []
        self.running = False
        self.lock = threading.Lock()

    def start(self):

        self.running = True

        server_thread = threading.Thread(
            target=self._run_server,
            daemon=True
        )

        server_thread.start()

    def _run_server(self):

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv_sock:

            srv_sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_REUSEADDR,
                1
            )

            try:
                srv_sock.bind((self.host, self.port))
                srv_sock.listen()

            except OSError:
                return

            while self.running:

                try:
                    conn, addr = srv_sock.accept()

                    client_handler = threading.Thread(
                        target=self._handle_client,
                        args=(conn,),
                        daemon=True
                    )

                    client_handler.start()

                except OSError:
                    break

    def _handle_client(self, conn):

        with conn:

            data = conn.recv(1024)

            if not data:
                return

            try:

                message = json.loads(data.decode("utf-8"))

                with self.lock:
                    #save live position if message is a player move
                if message.get("type") == "PLAYER_MOVE":
                    pid = message.get("player_id")
                    if pid:
                        remote_players[pid] = {
                            "x": message.get("x", 50),
                            "y": message.get("y", 50),
                            "score": message.get("score", 0),}
                        
                    self.event_log.append(message)
                    event_count = len(self.event_log)

                response = {
                    "status": "ACK",
                    "logged_events": event_count,
                    "received_type": message.get("type", "UNKNOWN"),
                    #send back all connected players so every window updates
                    "players": remote_players,
                }

            except json.JSONDecodeError:

                response = {
                    "status": "ERROR",
                    "reason": "Invalid JSON"
                }

            conn.sendall(json.dumps(response).encode("utf-8"))


def send_network_event_async(event_type, payload):

    def _worker():

        message = {
            "type": event_type,
            **payload
        }

        try:

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client_sock:

                client_sock.settimeout(1.0)

                client_sock.connect((SERVER_HOST, SERVER_PORT))

                client_sock.sendall(
                    json.dumps(message).encode("utf-8")
                )

                reply = client_sock.recv(1024).decode("utf-8")

                print(
                    f"[Socket Client] Sent {event_type} "
                    f"-> Server replied: {reply}"
                )

        except OSError:
            pass

    threading.Thread(
        target=_worker,
        daemon=True
    ).start()


# -----------------------------
# GAME OBJECT DICTIONARIES
# -----------------------------

player = {
    "x": 50,
    "y": 50,
    "speed": PLAYER_SPEED,
    "score": 0
}

coin = {
    "x": 300,
    "y": 200
}

enemy = {
    "x": 600,
    "y": 400,
    "speed": ENEMY_SPEED
}


# -----------------------------
# GAME VARIABLES
# -----------------------------

root = None
canvas = None

game_over = False

current_level = 1

active_enemies = [enemy]

# FIFO queue for the additional enemy at Level 2
enemy_spawn_queue = deque()

# Stores moving obstacles
obstacles = []

tracker = HighScoreTracker()

high_score = tracker.load()

point_multiplier = 1

selected_difficulty = 1

telemetry_server = GameTelemetryServer()

#LIFO stack storing recent player positions for rewind/undo ability
#stack to hold past (x, y) positions so player can undo moves
move_history_stack = []
#max undos per round
undo_charges = 3

#holds live coords & score of other connected players
remote_players = {}
#random id for this client window
player_id = f"P{random.randint(100, 999)}"

# -----------------------------
# INITIALIZE ENEMY QUEUE
# -----------------------------

def init_enemy_queue(base_speed):

    enemy_spawn_queue.clear()

    # Only one additional enemy is introduced at Level 2.
    # Levels 3 and 4 introduce obstacles instead.

    enemy_spawn_queue.append({
        "x": 0,
        "y": HEIGHT - ENEMY_SIZE,
        "speed": base_speed,
        "spawned_at_level": 2
    })


# -----------------------------
# OBSTACLE SYSTEM
# -----------------------------

def configure_obstacles(level):

    global obstacles

    if level == 3:

        # Introduce the first moving obstacle.

        obstacles = [
            {
                "x": 150,
                "y": 250,
                "width": 120,
                "height": 20,
                "speed_x": 4 + selected_difficulty,
                "speed_y": 0
            }
        ]

        print("Level 3: Moving obstacle introduced!")

    elif level == 4:

        # Increase the speed of the first obstacle.

        for obstacle in obstacles:
            obstacle["speed_x"] *= 1.5
            obstacle["speed_y"] *= 1.5

        # Introduce a second obstacle moving vertically.

        obstacles.append({
            "x": 450,
            "y": 100,
            "width": 20,
            "height": 120,
            "speed_x": 0,
            "speed_y": 4 + selected_difficulty
        })

        print("Level 4: Second moving obstacle introduced!")


# -----------------------------
# MOVE OBSTACLES
# -----------------------------

def move_obstacles():

    for obstacle in obstacles:

        # Move horizontally

        obstacle["x"] += obstacle["speed_x"]

        # Move vertically

        obstacle["y"] += obstacle["speed_y"]

        # Bounce off left and right boundaries

        if obstacle["x"] <= 0:

            obstacle["x"] = 0
            obstacle["speed_x"] *= -1

        elif obstacle["x"] + obstacle["width"] >= WIDTH:

            obstacle["x"] = WIDTH - obstacle["width"]
            obstacle["speed_x"] *= -1

        # Bounce off top and bottom boundaries

        if obstacle["y"] <= 0:

            obstacle["y"] = 0
            obstacle["speed_y"] *= -1

        elif obstacle["y"] + obstacle["height"] >= HEIGHT:

            obstacle["y"] = HEIGHT - obstacle["height"]
            obstacle["speed_y"] *= -1


# -----------------------------
# MOVE PLAYER
# -----------------------------

def move_player(event):

    if game_over:
        return

    #save current spot onto stack before moving
    if event.keysym in ("Up", "Down", "Left", "Right"):
        move_history_stack.append((player["x"], player["y"]))
        #keep stack max 15 moves so it doesnt get huge
        if len(move_history_stack) > 15:
            move_history_stack.pop(0)

    if event.keysym == "Up":
        player["y"] -= player["speed"]

    elif event.keysym == "Down":
        player["y"] += player["speed"]

    elif event.keysym == "Left":
        player["x"] -= player["speed"]

    elif event.keysym == "Right":
        player["x"] += player["speed"]

    # Prevent player from leaving the screen

    player["x"] = max(
        0,
        min(player["x"], WIDTH - PLAYER_SIZE)
    )

    player["y"] = max(
        0,
        min(player["y"], HEIGHT - PLAYER_SIZE)
    )

    check_collisions()

    draw_game()


def undo_last_move(event=None):
    '''
    function: "undo_last_move(event)"
    - check if game is over first
    - if stack has moves & undo_charges > 0, pop last (x, y) off stack
    - move player back to that spot & subtract 1 charge
    - tell server abt the undo & redraw screen
    '''
    global undo_charges
    #cant undo if game already ended
    if game_over:
        return
    #only undo if stack isnt empty & we still have charges left
    if len(move_history_stack) > 0 and undo_charges > 0:
        #pop most recent position off stack
        prev_x, prev_y = move_history_stack.pop()
        player["x"] = prev_x
        player["y"] = prev_y
        undo_charges -= 1
        #send undo event to server in background
        send_network_event_async(
            "PLAYER_UNDO",
            {"x": prev_x, "y": prev_y, "charges_left": undo_charges},
        )
        #redraw screen so player sees old spot asap
        draw_game()

# -----------------------------
# MOVE COIN
# -----------------------------

def dp_best_coin_spot():
    '''
    function: "dp_best_coin_spot()"
    - split screen into 50x50 grid cells & make 2d dp table
    - loop thru every cell & find closest distance to any enemy or obstacle
    - use dp formula combining cell safety + best top/left neighbor score
    - pick cell with highest score & return its (x, y) spot
    - time: O(R * C * E), space: O(R * C)
    '''
    cell_size = 50
    grid_cols = WIDTH // cell_size
    grid_rows = HEIGHT // cell_size

    #2d dp table storing safety score for each grid cell
    dp = [[0.0 for _ in range(grid_cols)] for _ in range(grid_rows)]

    for r in range(grid_rows):
        for c in range(grid_cols):
            #get center pixel of current cell
            cx = c * cell_size + cell_size // 2
            cy = r * cell_size + cell_size // 2

            #find min distance from this cell to any enemy or obstacle
            min_threat_dist = float("inf")
            for curr_enemy in active_enemies:
                dist = math.hypot(cx - curr_enemy["x"], cy - curr_enemy["y"])
                min_threat_dist = min(min_threat_dist, dist)
            for obs in obstacles:
                dist = math.hypot(cx - obs["x"], cy - obs["y"])
                min_threat_dist = min(min_threat_dist, dist)

            #dp step: combine local safety with best neighbor above or left
            best_neighbor = 0.0
            if r > 0:
                best_neighbor = max(best_neighbor, dp[r - 1][c])
            if c > 0:
                best_neighbor = max(best_neighbor, dp[r][c - 1])

            dp[r][c] = min_threat_dist + 0.25 * best_neighbor

    #loop thru dp table to find cell with highest safety score
    best_r, best_c = 0, 0
    best_score = -1.0
    for r in range(grid_rows):
        for c in range(grid_cols):
            if dp[r][c] > best_score:
                best_score = dp[r][c]
                best_r, best_c = r, c

    #turn grid cell back into pixel coords inside screen bounds
    best_x = max(0, min(best_c * cell_size + 10, WIDTH - COIN_SIZE))
    best_y = max(0, min(best_r * cell_size + 10, HEIGHT - COIN_SIZE))
    return best_x, best_y



def move_coin():
    #use dp function to put coin in safest spot away from enemies
    coin["x"], coin["y"] = dp_best_coin_spot()
    draw_game()


# -----------------------------
# GREEDY ENEMY ALGORITHM
# -----------------------------

def greedy_next_step(curr_enemy, target_player):

    spd = curr_enemy["speed"]

    candidate_offsets = [
        (-spd, -spd), (0, -spd), (spd, -spd),
        (-spd, 0),    (0, 0),    (spd, 0),
        (-spd, spd),  (0, spd),  (spd, spd)
    ]

    best_x = curr_enemy["x"]
    best_y = curr_enemy["y"]

    min_dist = float("inf")

    for dx, dy in candidate_offsets:

        nx = max(
            0,
            min(curr_enemy["x"] + dx, WIDTH - ENEMY_SIZE)
        )

        ny = max(
            0,
            min(curr_enemy["y"] + dy, HEIGHT - ENEMY_SIZE)
        )

        dist = math.hypot(
            target_player["x"] - nx,
            target_player["y"] - ny
        )

        if dist < min_dist:

            min_dist = dist

            best_x = nx
            best_y = ny

    return best_x, best_y


# -----------------------------
# MOVE ENEMIES
# -----------------------------

def move_enemy():

    if game_over:
        return

    for current_enemy in active_enemies:

        new_x, new_y = greedy_next_step(
            current_enemy,
            player
        )

        current_enemy["x"] = new_x
        current_enemy["y"] = new_y


# -----------------------------
# COLLISION DETECTION
# -----------------------------

def rectangles_overlap(x1, y1, w1, h1, x2, y2, w2, h2):

    return (
        x1 < x2 + w2
        and x1 + w1 > x2
        and y1 < y2 + h2
        and y1 + h1 > y2
    )


# -----------------------------
# CHECK COLLISIONS
# -----------------------------

def check_collisions():

    global game_over
    global high_score
    global current_level

    if game_over:
        return

    # -------------------------
    # PLAYER AND COIN COLLISION
    # -------------------------

    if rectangles_overlap(
        player["x"],
        player["y"],
        PLAYER_SIZE,
        PLAYER_SIZE,
        coin["x"],
        coin["y"],
        COIN_SIZE,
        COIN_SIZE
    ):

        # Apply difficulty bonus to score.

        player["score"] += point_multiplier

        # Save high score if a new record is achieved.

        if player["score"] > high_score:

            high_score = player["score"]

            tracker.save(high_score)

        # Advance to the next level.

        if current_level < MAX_LEVEL:

            current_level += 1

            # Level 2: Spawn one additional enemy.

            if current_level == 2:

                if enemy_spawn_queue:

                    next_enemy = enemy_spawn_queue.popleft()

                    active_enemies.append(next_enemy)

            # Level 3: Introduce moving obstacles.

            elif current_level == 3:

                configure_obstacles(3)

            # Level 4: Introduce another obstacle and increase speed.

            elif current_level == 4:

                configure_obstacles(4)

        # Send progress information to the server.

        send_network_event_async(
            "LEVEL_UP",
            {
                "level": current_level,
                "score": player["score"],
                "active_enemies": len(active_enemies),
                "active_obstacles": len(obstacles)
            }
        )

        # Generate a new coin.

        move_coin()

    # -------------------------
    # PLAYER AND ENEMY COLLISION
    # -------------------------

    for current_enemy in active_enemies:

        if rectangles_overlap(
            player["x"],
            player["y"],
            PLAYER_SIZE,
            PLAYER_SIZE,
            current_enemy["x"],
            current_enemy["y"],
            ENEMY_SIZE,
            ENEMY_SIZE
        ):

            end_game()
            return

    # -------------------------
    # PLAYER AND OBSTACLE COLLISION
    # -------------------------

    for obstacle in obstacles:

        if rectangles_overlap(
            player["x"],
            player["y"],
            PLAYER_SIZE,
            PLAYER_SIZE,
            obstacle["x"],
            obstacle["y"],
            obstacle["width"],
            obstacle["height"]
        ):

            end_game()
            return


# -----------------------------
# GAME OVER
# -----------------------------

def end_game():

    global game_over

    if not game_over:

        game_over = True

        send_network_event_async(
            "GAME_OVER",
            {
                "final_level": current_level,
                "final_score": player["score"]
            }
        )

# -----------------------------
# DRAW GAME
# -----------------------------

def draw_game():

    canvas.delete("all")

    # Draw player (blue square)

    canvas.create_rectangle(
        player["x"],
        player["y"],
        player["x"] + PLAYER_SIZE,
        player["y"] + PLAYER_SIZE,
        fill="blue"
    )

    #draw any other connected players in green
    for pid, pdata in list(remote_players.items()):
        canvas.create_rectangle(
            pdata["x"], pdata["y"],
            pdata["x"] + PLAYER_SIZE, pdata["y"] + PLAYER_SIZE,
            fill="green", outline="darkgreen",
        )
        #show other players id & score above their square
        canvas.create_text(
            pdata["x"] + PLAYER_SIZE // 2, pdata["y"] - 8,
            text=f"{pid} ({pdata['score']})", fill="darkgreen", font=("Arial", 9, "bold"),
        )

    # Draw coin (yellow circle)

    canvas.create_oval(
        coin["x"],
        coin["y"],
        coin["x"] + COIN_SIZE,
        coin["y"] + COIN_SIZE,
        fill="gold",
        outline="orange"
    )

    # Draw all active enemies (red squares)

    for current_enemy in active_enemies:

        canvas.create_rectangle(
            current_enemy["x"],
            current_enemy["y"],
            current_enemy["x"] + ENEMY_SIZE,
            current_enemy["y"] + ENEMY_SIZE,
            fill="red"
        )

    # Draw moving obstacles (purple rectangles)

    for obstacle in obstacles:

        canvas.create_rectangle(
            obstacle["x"],
            obstacle["y"],
            obstacle["x"] + obstacle["width"],
            obstacle["y"] + obstacle["height"],
            fill="purple",
            outline="darkred",
            width=2
        )

    # Display score

    canvas.create_text(
        70,
        20,
        text="Score: " + str(player["score"]),
        fill="black",
        font=("Arial", 14, "bold")
    )

    # Display current level

    canvas.create_text(
        WIDTH / 2,
        20,
        text=f"Level: {current_level}/{MAX_LEVEL}",
        fill="darkgreen",
        font=("Arial", 14, "bold")
    )

    # Display high score

    canvas.create_text(
        WIDTH - 90,
        20,
        text="High Score: " + str(high_score),
        fill="black",
        font=("Arial", 14, "bold")
    )

    # Display active enemies and obstacles

    canvas.create_text(
        WIDTH / 2,
        HEIGHT - 15,
        text=f"Enemies: {len(active_enemies)} | Obstacles: {len(obstacles)}",
        fill="black",
        font=("Arial", 11)
    )

    # Display level-specific instructions

    if current_level == 1:

        level_message = "Level 1: Avoid the enemy and collect coins!"

    elif current_level == 2:

        level_message = "Level 2: Watch out! Another enemy has appeared!"

    elif current_level == 3:

        level_message = "Level 3: Watch out for moving obstacles!"

    else:

        level_message = "Level 4: More obstacles and faster movement!"

    canvas.create_text(
        WIDTH / 2,
        45,
        text=level_message,
        fill="darkblue",
        font=("Arial", 11, "bold")
    )

    # Display Game Over message

    if game_over:

        canvas.create_rectangle(
            150,
            175,
            550,
            330,
            fill="white",
            outline="red",
            width=3
        )

        canvas.create_text(
            WIDTH / 2,
            HEIGHT / 2 - 30,
            text="GAME OVER!",
            fill="red",
            font=("Arial", 32, "bold")
        )

        canvas.create_text(
            WIDTH / 2,
            HEIGHT / 2 + 15,
            text="Final Score: " + str(player["score"]),
            fill="black",
            font=("Arial", 18)
        )

        canvas.create_text(
            WIDTH / 2,
            HEIGHT / 2 + 50,
            text="Click Restart Game to play again",
            fill="darkblue",
            font=("Arial", 12)
        )


# -----------------------------
# RESET GAME
# -----------------------------

def reset_game():

    global game_over
    global current_level
    global active_enemies
    global obstacles
    global undo_charges

    # Reset player

    player["x"] = 50
    player["y"] = 50
    player["score"] = 0

    #clear old move history & reset undo charges
    move_history_stack.clear()
    undo_charges = 3

    # Reset level

    current_level = 1

    # Calculate enemy speed based on difficulty

    base_speed = ENEMY_SPEED + (
        selected_difficulty - 1
    ) * 2

    # Reset primary enemy

    enemy["x"] = WIDTH - ENEMY_SIZE
    enemy["y"] = HEIGHT - ENEMY_SIZE
    enemy["speed"] = base_speed

    active_enemies = [enemy]

    # Reset enemy queue

    init_enemy_queue(base_speed)

    # Remove all obstacles

    obstacles.clear()

    # Reset coin

    coin["x"] = 300
    coin["y"] = 200

    move_coin()

    # Restart game

    game_over = False

    draw_game()


# -----------------------------
# MAIN GAME LOOP
# -----------------------------

def game_loop():

    if not game_over:

        # Move enemies

        move_enemy()

        # Move obstacles

        move_obstacles()

        # Check collisions

        check_collisions()

        # Draw updated game

        draw_game()

    # Schedule next game loop

    root.after(100, game_loop)


# -----------------------------
# MAIN FUNCTION
# -----------------------------

def sync_players_thread():
    '''
    function: "sync_players_thread()"
    - runs in a background thread so sockets dont freeze the game screen
    - keeps sending our (x, y, score) to the server & gets back other players
    '''
    def worker():
        while not game_over:
            try:
                #connect to server & send our current spot
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(0.5)
                sock.connect((SERVER_HOST, SERVER_PORT))
                msg = {
                    "type": "PLAYER_MOVE",
                    "player_id": player_id,
                    "x": player["x"],
                    "y": player["y"],
                    "score": player["score"],
                }
                sock.sendall(json.dumps(msg).encode("utf-8"))
                #read server reply & save other players coords
                reply = json.loads(sock.recv(4096).decode("utf-8"))
                sock.close()
                for pid, pdata in reply.get("players", {}).items():
                    if pid != player_id:
                        remote_players[pid] = pdata
            except Exception:
                pass
            #pause briefly before next update
            time.sleep(0.1)
    #start daemon thread so it closes automatically when game exits
    t = threading.Thread(target=worker, daemon=True)
    t.start()



def main():

    global root
    global canvas
    global point_multiplier
    global selected_difficulty
    global active_enemies

    # Command-line arguments

    parser = argparse.ArgumentParser(
        description="Catch the Coin"
    )

    parser.add_argument(
        "--difficulty",
        type=int,
        default=1,
        choices=[1, 2, 3, 4, 5]
    )

    args = parser.parse_args()

    selected_difficulty = args.difficulty

    # Calculate recursive score multiplier

    point_multiplier = calculate_bonus(
        selected_difficulty
    )

    # Calculate enemy speed

    base_speed = ENEMY_SPEED + (
        selected_difficulty - 1
    ) * 2

    enemy["speed"] = base_speed

    # Initialize enemy queue

    active_enemies = [enemy]

    init_enemy_queue(base_speed)

    # Start background TCP server

    telemetry_server.start()

    #start background thread for multiplayer sync
    sync_players_thread()

    # Create game window

    root = tk.Tk()

    root.title("Catch the Coin")

    root.resizable(False, False)

    # Create canvas

    canvas = tk.Canvas(
        root,
        width=WIDTH,
        height=HEIGHT,
        bg=BACKGROUND_COLOR
    )

    canvas.pack()

    # Instructions

    instructions = tk.Label(
        root,
        text=(
            f"Difficulty: Level {selected_difficulty} "
            f"(+{point_multiplier} points per coin) | "
            "Use arrow keys to collect coins and avoid "
            "enemies and obstacles!"
        ),
        font=("Arial", 11)
    )

    instructions.pack(pady=5)

    # Restart button

    restart_button = tk.Button(
        root,
        text="Restart Game",
        command=reset_game
    )

    restart_button.pack(pady=5)

    # Keyboard controls

    root.bind("<Up>", move_player)
    root.bind("<Down>", move_player)
    root.bind("<Left>", move_player)
    root.bind("<Right>", move_player)
    
    root.bind("<z>", undo_last_move)
    root.bind("<Z>", undo_last_move)

    # Draw initial game

    draw_game()

    # Start game loop

    root.after(100, game_loop)

    # Keep window running

    root.mainloop()


# -----------------------------
# RUN GAME
# -----------------------------

if __name__ == "__main__":
    main()
