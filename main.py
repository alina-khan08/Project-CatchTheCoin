import argparse
from collections import deque
import json
import math
import os
import random
import socket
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

#Making sure max level player can reach is 4
MAX_LEVEL = 4

#Network configuration
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 65432

BACKGROUND_COLOR = "white"


# Object oriented programming for high score
class HighScoreTracker:
    # Reads and writes the highscore onto the disk
    def __init__(self, filename="highscore.json"):
        self.filename = filename

    def load(self):
        # Reads the highscore from JSON
        if os.path.exists(self.filename):
            try:
                with open(self.filename, "r") as f:
                    return json.load(f).get("high_score", 0)
            except (json.JSONDecodeError, IOError):
                return 0
        return 0

    def save(self, score):
        # Write the high score to JSON
        with open(self.filename, "w") as f:
            json.dump({"high_score": score}, f, indent=4)


############
# RECURSION
############
def calculate_bonus(difficulty):
    # Recursively calculates score multiplier based on difficulty level (1 to 5)
    if difficulty <= 1:
        return 1
    return 2 + calculate_bonus(difficulty - 1)


class GameTelemetryServer:
    """
    Concurrent TCP server running on a background daemon thread.
    Listens for LEVEL_UP and GAME_OVER messages from the game client
    and sends back an acknowledgment message.
    """
    def __init__(self, host=SERVER_HOST, port=SERVER_PORT):
        self.host = host
        self.port = port
        self.event_log = []
        self.running = False

    def start(self):
        # Run server accept-loop in a separate thread
        self.running = True
        server_thread = threading.Thread(target=self._run_server, daemon=True)
        server_thread.start()

    def _run_server(self):
        # Bind TCP socket and listen for client messages
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv_sock:
            srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                srv_sock.bind((self.host, self.port))
                srv_sock.listen()
            except OSError:
                # Port already bound if another instance is running
                return

            while self.running:
                try:
                    conn, addr = srv_sock.accept()
                    # Handle each client connection concurrently in its own thread
                    client_handler = threading.Thread(
                        target=self._handle_client, args=(conn,), daemon=True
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
                self.event_log.append(message)
                response = {
                    "status": "ACK",
                    "logged_events": len(self.event_log),
                    "received_type": message.get("type", "UNKNOWN")
                }
            except json.JSONDecodeError:
                response = {"status": "ERROR", "reason": "Invalid JSON"}

            conn.sendall(json.dumps(response).encode("utf-8"))


def send_network_event_async(event_type, payload):
    # Sends a client message to the server inside a worker thread so network I/O never blocks the Tkinter main UI loop.
    def _worker():
        message = {"type": event_type, **payload}
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client_sock:
                client_sock.settimeout(1.0)
                client_sock.connect((SERVER_HOST, SERVER_PORT))
                client_sock.sendall(json.dumps(message).encode("utf-8"))
                reply = client_sock.recv(1024).decode("utf-8")
                # Optional debug output confirming server handler response
                print(f"[Socket Client] Sent {event_type} -> Server replied: {reply}")
        except OSError:
            pass

    threading.Thread(target=_worker, daemon=True).start()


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

# Level 4 Progression & Enemy List
current_level = 1
active_enemies = [enemy]

# Stores queued enemy spawns for levels 2, 3, and 4 in First-In, First-Out order
enemy_spawn_queue = deque()

# Global tracker for highscores and bonus calculations
tracker = HighScoreTracker()
high_score = tracker.load()
point_multiplier = 1
selected_difficulty = 1

# Instantiate background telemetry server
telemetry_server = GameTelemetryServer()


def init_enemy_queue(base_speed):
    #Populates the FIFO queue with enemy configurations for Levels 2, 3, and 4
    
    enemy_spawn_queue.clear()
    spawn_corners = [
        (0, HEIGHT - ENEMY_SIZE),          # Level 2 enemy spawn (bottom-left)
        (WIDTH - ENEMY_SIZE, 0),           # Level 3 enemy spawn (top-right)
        (WIDTH // 2, HEIGHT - ENEMY_SIZE)  # Level 4 enemy spawn (bottom-center)
    ]
    for idx, (sx, sy) in enumerate(spawn_corners, start=2):
        enemy_spawn_queue.append({
            "x": sx,
            "y": sy,
            "speed": base_speed,
            "spawned_at_level": idx
        })


# -----------------------------
# MOVE PLAYER
# -----------------------------

def move_player(event):

    if game_over:
        return

    # Move player using arrow keys

    if event.keysym == "Up":
        player["y"] -= player["speed"]

    elif event.keysym == "Down":
        player["y"] += player["speed"]

    elif event.keysym == "Left":
        player["x"] -= player["speed"]

    elif event.keysym == "Right":
        player["x"] += player["speed"]

    # Prevent player from leaving the screen

    player["x"] = max(0, min(player["x"], WIDTH - PLAYER_SIZE))
    player["y"] = max(0, min(player["y"], HEIGHT - PLAYER_SIZE))

    check_collisions()
    draw_game()


# -----------------------------
# MOVE COIN
# -----------------------------

def move_coin():

    # Generate a new random coin position

    coin["x"] = random.randint(0, WIDTH - COIN_SIZE)
    coin["y"] = random.randint(0, HEIGHT - COIN_SIZE)

    draw_game()



def greedy_next_step(curr_enemy, target_player):
    #Evaluates all 8 neighboring directional moves (plus staying still) and greedily selects the single immediate move that minimizes Euclidean distance to the player's current coordinates.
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
        nx = max(0, min(curr_enemy["x"] + dx, WIDTH - ENEMY_SIZE))
        ny = max(0, min(curr_enemy["y"] + dy, HEIGHT - ENEMY_SIZE))
        dist = math.hypot(target_player["x"] - nx, target_player["y"] - ny)
        if dist < min_dist:
            min_dist = dist
            best_x, best_y = nx, ny

    return best_x, best_y


# -----------------------------
# MOVE ENEMY (BASIC AI)
# -----------------------------

def move_enemy():

    if game_over:
        return

    # Moves every active enemy spawned across the current level (up to 4 enemies)
    for current_enemy in active_enemies:
        new_x, new_y = greedy_next_step(current_enemy, player)
        current_enemy["x"] = new_x
        current_enemy["y"] = new_y


# -----------------------------
# CHECK COLLISIONS
# -----------------------------

def check_collisions():

    global game_over, high_score, current_level

    # Check if player touches coin

    if (
        player["x"] < coin["x"] + COIN_SIZE
        and player["x"] + PLAYER_SIZE > coin["x"]
        and player["y"] < coin["y"] + COIN_SIZE
        and player["y"] + PLAYER_SIZE > coin["y"]
    ):

        # Increase score

        player["score"] += 1

        # Save high score to file using the object oriented programming tracker if the record is broken
        if player["score"] > high_score:
            high_score = player["score"]
            tracker.save(high_score)

        
        # Each time the player catches a coin, advance 1 level (capped at 4)and dequeue 1 new enemy from enemy_spawn_queue.
        if current_level < MAX_LEVEL:
            current_level += 1
            if enemy_spawn_queue:
                next_enemy = enemy_spawn_queue.popleft()
                active_enemies.append(next_enemy)

        # Send level/score progress asynchronously
        send_network_event_async(
            "LEVEL_UP",
            {
                "level": current_level,
                "score": player["score"],
                "active_enemies": len(active_enemies)
            }
        )

        # Generate another coin

        move_coin()

    # Check if any active enemy catches player

    for current_enemy in active_enemies:
        if (
            player["x"] < current_enemy["x"] + ENEMY_SIZE
            and player["x"] + PLAYER_SIZE > current_enemy["x"]
            and player["y"] < current_enemy["y"] + ENEMY_SIZE
            and player["y"] + PLAYER_SIZE > current_enemy["y"]
        ):
            if not game_over:
                game_over = True
                # Notify server on game over
                send_network_event_async(
                    "GAME_OVER",
                    {"final_level": current_level, "final_score": player["score"]}
                )
            break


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

    # Draw coin (yellow circle)

    canvas.create_oval(
        coin["x"],
        coin["y"],
        coin["x"] + COIN_SIZE,
        coin["y"] + COIN_SIZE,
        fill="gold",
        outline="orange"
    )

    # Draw all active enemies (red squares, 1 per level up to 4)

    for current_enemy in active_enemies:
        canvas.create_rectangle(
            current_enemy["x"],
            current_enemy["y"],
            current_enemy["x"] + ENEMY_SIZE,
            current_enemy["y"] + ENEMY_SIZE,
            fill="red"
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
        text=f"Level: {current_level}/{MAX_LEVEL} (Enemies: {len(active_enemies)})",
        fill="darkgreen",
        font=("Arial", 14, "bold")
    )

    canvas.create_text(
        WIDTH - 90,
        20,
        text="High Score: " + str(high_score),
        fill="black",
        font=("Arial", 14, "bold")
    )

    # Display game over message

    if game_over:

        canvas.create_text(
            WIDTH / 2,
            HEIGHT / 2,
            text="GAME OVER!",
            fill="red",
            font=("Arial", 32, "bold")
        )

        canvas.create_text(
            WIDTH / 2,
            HEIGHT / 2 + 45,
            text="Final Score: " + str(player["score"]),
            fill="black",
            font=("Arial", 18)
        )


# -----------------------------
# RESET GAME
# -----------------------------

def reset_game():

    global game_over, current_level, active_enemies

    # Reset player

    player["x"] = 50
    player["y"] = 50
    player["score"] = 0

    
    current_level = 1
    base_speed = ENEMY_SPEED + (selected_difficulty - 1) * 2

    # Reset primary enemy (re-applying selected difficulty speed boost)
    enemy["x"] = WIDTH - ENEMY_SIZE
    enemy["y"] = HEIGHT - ENEMY_SIZE
    enemy["speed"] = base_speed

    active_enemies = [enemy]
    init_enemy_queue(base_speed)

    # Reset coin

    move_coin()

    # Restart game

    game_over = False

    draw_game()


# -----------------------------
# MAIN GAME LOOP
# -----------------------------

def game_loop():

    if game_over:
        draw_game()
        return

    # Move enemy

    move_enemy()

    # Check collisions

    check_collisions()

    # Draw updated game

    draw_game()

    # Repeat game loop every 100 milliseconds

    root.after(100, game_loop)


# -----------------------------
# MAIN FUNCTION
# -----------------------------

def main():

    global root, canvas, point_multiplier, selected_difficulty, active_enemies

    # Command-line arguments
    parser = argparse.ArgumentParser(description="Catch the Coin")
    parser.add_argument("--difficulty", type=int, default=1, choices=[1, 2, 3, 4, 5])
    args = parser.parse_args()
    selected_difficulty = args.difficulty

    # Calculates the bonus score using the recursive function
    point_multiplier = calculate_bonus(selected_difficulty)
    base_speed = ENEMY_SPEED + (selected_difficulty - 1) * 2
    enemy["speed"] = base_speed

    # Initialize Queue & Start Concurrent Socket Server
    active_enemies = [enemy]
    init_enemy_queue(base_speed)
    telemetry_server.start()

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
        text=f"Difficulty: Level {selected_difficulty} (+{point_multiplier} pts/coin) | Use arrow keys to collect coins (Max 4 Levels, +1 Enemy/Level)!",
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
