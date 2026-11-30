import cv2
import torch
import os
from ultralytics import YOLO
from deepface import DeepFace
import speech_recognition as sr
from speech_recognition import Recognizer
import pyttsx3
import webbrowser
import serial
from serial.tools import list_ports
import time
import threading
from ollama import chat
import subprocess
import pocketsphinx
from pathlib import Path
from PIL import Image
import json
import pickle
import tkinter as tk
import keyboard
from skimage.metrics import structural_similarity as ssim
import queue
from concurrent.futures import ThreadPoolExecutor
import pyrealsense2 as rs
import numpy as np
from transformers import CLIPProcessor, CLIPModel

# classes created

from eye_animation import GIFPlayer
from face_greeting import load_db, get_face_embedding, get_similarity_score, associate_name_with_face, process_face, recognize_face
from angle_estimation import load_calibration, find_angle_from_bbox, find_angle_from_pixel_center

recognizer = Recognizer()

camera_matrix, dist_coeffs = load_calibration()

# load pretrained models

model = YOLO("yolov8n.pt")
embed_model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32")
processor = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")

possible_labels = ["A photo of a screw", "A photo of a battery"]

cache_path = "output_frames/embedding_cache.pkl"
face_db_path = 'face_memory/face_db.pkl'
face_images_dir = 'face_memory/face_images'

name_db = {}

# boolean flags

hunting_mode = False
target_object = ""
cam_thread_running = False
face_detection_mode = False
object_found = False

# turning and moving forward flags 

turning_in_progress = False 
turning_to_face_object_mode = False 
moving_forward_in_progress = False
moving_towards_object_mode = False

approaching_phase_type = None


arduino_write_block = threading.Lock()

state_lock = threading.Lock()

greeting_thread_running = False


# global variables for face detecting loop

latest_face_embedding = None
pending_greeting = None
people_greeted_this_session = set()
face_state_lock = threading.Lock()

if not os.path.exists('output_frames'):
    os.makedirs('output_frames')

frame_count = 0
frame_skip = 5
image_count = 0

# depth camera setup

pipeline = rs.pipeline()
config = rs.config()
config.enable_stream(rs.stream.depth, 640, 480, rs.format.z16, 30)
config.enable_stream(rs.stream.color, 640, 480, rs.format.bgr8, 30)

profile = pipeline.start(config)

align_to = rs.stream.color
align = rs.align(align_to)

# history of moves made

moves_made = []

# tk animation 

animation_player = None
root = None 


def recognize_arduino_port():
    ports = list(serial.tools.list_ports.comports())
    keywords = ['arduino', 'ch340', 'ch341', 'ftdi', 'cp210', 'usb serial']

    for p in ports:
        if (p.description.lower() in keywords) or ((p.manufacturer or '').lower() in keywords):
            return p.device
    print("No arduino has been found")
    for p in ports:
        print(f"{p.device} - {p.description}")
    return None

def find_arduino():
    ports = serial.tools.list_ports.comports()
    for port in ports:
        # Check if 'arduino' is in the description (case-insensitive)
        if "arduino" in port.description.lower():
            print(f"Arduino found on port: {port.device} ({port.description})")
            return port.device
            
    print("No Arduino detected. Check your USB connection.")
    return None

arduino_port = find_arduino()

# arduino_port = recognize_arduino_port()

# port = "/dev/ttyACM0"    # to be used on raspberry pi or jetson orin nano
    
arduino = serial.Serial(port="COM3", baudrate=9600, timeout=0.1)
arduino.reset_input_buffer()

deadline = time.time() + 10
while time.time() < deadline:
    if arduino.readline(errors = "ignore").strip() == "READY":
        break
else:
    raise RuntimeError("Arduino was not ready to recieve or send commands")


def send_turning_message_to_arduino(delta_angle):
    with arduino_write_block:
        arduino.write(f"TURN {delta_angle:.2f} degrees\n".encode('utf-8'))
    print(f"Sent message to turn {delta_angle:.2f} degrees to Arduino")
    return True 

def send_distance_message_to_arduino(distance):
    with arduino_write_block:
        arduino.write(f"GO FORWARD {distance:.2f} cm\n".encode('utf-8'))
    print(f"Sent message to go forward {distance:.2f} cm to Arduino")
    return True


def send_action_message_to_arduino(action):
    with arduino_write_block:
        # arduino.write(f"The robot should {action}".encode('utf-8'))
        print(f"Sent message to {action} to Arduino")


def read_message_from_arduino():
    global turning_in_progress, moving_forward_in_progress, approaching_phase_type

    while True: 
        try:
            response = arduino.readline().decode('utf-8').strip()
            if not response:
                continue 
            if response == 'DONE TURNING':
                with face_state_lock:
                    turning_in_progress = False
                    if approaching_phase_type == 'turning_lock':
                        approaching_phase_type = 'moving'
            elif response == 'DONE MOVING FORWARD':
                with face_state_lock:
                    moving_forward_in_progress = False
                    if approaching_phase_type == 'moving_lock':
                        approaching_phase_type = None
                    
            elif response.startswith("TARGET") or response.startswith("YAW"):
                print(f"Arduino response: {response}")
        except Exception as e:
            print(f"Error reading from Arduino: {e}")

arduino_reader_thread = threading.Thread(target=read_message_from_arduino, daemon=True)
arduino_reader_thread.start()

def save_convo_to_json(user_input, response):
    convo = {
        "user_input": user_input,
        "response": response,
    }
    with open("conversation_history.json", "a") as f:
        json.dump(convo, f)
        f.write("\n")
        

recognizer = sr.Recognizer()


speech_executor = ThreadPoolExecutor(max_workers=1)

def speech_worker(text):
    engine = pyttsx3.init()
    engine.say(text)
    start_time = time.perf_counter()
    engine.runAndWait()
    end_time = time.perf_counter()
    del engine
    speaking_time = end_time - start_time
    return speaking_time
    # subprocess.run(["espeak", text])

def speak(text):
    # submit the worker without arguments; the worker reads from speech_queue
    future = speech_executor.submit(speech_worker, text)
    return future


def explore_mode():
    detected_walls = {}
    distance = read_message_from_arduino()

    is_over = False

    prompt = f"""

    You are a robot navigatig in a room 

    Look at your previous action, unless it is the first action you do.
    The distance from an obstacle is {distance}

    what should you do? 
    Respond by either: forward, backward, left, or right

    save your actions with an index, so it would be: 1forward, 2left, 3right, etc. 
    """

    messages = [
        {
            "role":"user",
            "content": prompt
        },
    ]

    response = chat(model="llama3.2:latest", messages=messages)
    messages.append(response.message) # type: ignore
    direction = response.message.content[1:] # type: ignore
    moves_made.append(direction)
    send_action_message_to_arduino(direction)


def send_speech_to_ollama(text):
    prompt = text 
    messages = [
        {
            "role": "user",
            "content": prompt
        },
    ]
    response = chat(model="llama3.2:1b", messages=messages)
    return response["message"]["content"]


# Automatically naming objects from images taken by the object_tracking model

def name_and_embed_saved_image(image_path):
    pil_image = Image.open(image_path).convert("RGB")
    text_inputs = processor(
        text=possible_labels, 
        images=pil_image, 
        return_tensors="pt", 
        padding=True
    )

    with torch.no_grad():
        outputs = embed_model(**text_inputs)

    logits = outputs.logits_per_image
    probs = logits.softmax(dim=-1).squeeze(0)
    best_idx = probs.argmax().item()
    best_label = possible_labels[best_idx].replace("a photo of a", "")
    best_confidence = probs[best_idx].item()

    print(f"detected {best_label} with a {best_confidence} confidence")

    # saving the image into the correct folder
    
    label_folder = f"output_frames/{best_label}"
    os.makedirs(label_folder, exist_ok=True)
    new_label = os.path.basename(image_path)
    new_image_path = os.path.join(label_folder, new_label)
    pil_image.save(new_image_path)

    # cache the embedding of the image

    embedding = get_image_embedding(pil_image)
    
    cache = load_cache()
    cache.append({
        "label": best_label,
        "image_path": new_image_path,
        "embedding": embedding,
        "confidence": best_confidence
    })

    save_cache(cache)

    print(f"Saved to {new_image_path} with a total of {len(cache)} total entries")

    return embedding, best_label


    
def get_image_embedding(pil_image):
    inputs = processor(images=pil_image, return_tensors="pt")
    with torch.no_grad():
        image_embedding = embed_model.get_image_features(**inputs)
        if not isinstance(image_embedding, torch.Tensor):
            image_embedding = image_embedding.pooler_output
        image_embedding = image_embedding / image_embedding.norm(p=2, dim=-1, keepdim=True)
    return image_embedding.squeeze(0)

def load_cache():
    if os.path.exists(cache_path):
        with open(cache_path, "rb") as f:
            return pickle.load(f)
    return []

def save_cache(cache):
    with open(cache_path, "wb") as f:
        pickle.dump(cache, f)

def find_best_match_in_database(live_frame_embedding, spoken_label=None):
    cache = load_cache()

    if not cache:
        print("Database is empty, keep exploring!")
        return None, 0.0

    best_score = -1
    best_label = "" 

    for entry in cache:
        if spoken_label and spoken_label.lower() not in entry["label"]:
            continue

        cached_embedding = entry["embedding"]
        score = torch.dot(live_frame_embedding, cached_embedding).item()

        if score > best_score:
            best_score = entry["confidence"]
            best_label = entry["label"]

    print(f"best match is: {best_label}, with a {best_score} similarity")
    return best_score, best_label


# creating a logic to embed images as numerical vectors to optimize image database search


def camera_loop(model, name_queue):

    global frame_count, hunting_mode, target_object
    global latest_face_embedding, pending_greeting
    global angle_x
    global turning_in_progress, turning_to_face_object_mode
    global moving_forward_in_progress, moving_towards_object_mode
    global approaching_phase_type

    os.makedirs(f'output_frames/objects', exist_ok=True)
    os.makedirs(f'output_frames/faces', exist_ok=True)

    live_embedding = None
    
    while cam_thread_running:
        try:

            timer = cv2.getTickCount()

            rs_frames = pipeline.wait_for_frames()

            aligned_frames = align.process(rs_frames)
            depth_frame = aligned_frames.get_depth_frame()
            color_frame = aligned_frames.get_color_frame()

            if not depth_frame or not color_frame:
                continue

            frame_count += 1

            # convert depth images into np arrays 

            depth_image = np.asanyarray(depth_frame.get_data())
            color_image = np.asanyarray(color_frame.get_data())

            # fps = pipeline.get_active_profile().get_device().first_color_sensor().get_option(rs.option.frame_rate)
            

            # face detection

            detected_faces = DeepFace.extract_faces(color_image, detector_backend='opencv', enforce_detection=False)

            if len(detected_faces) > 0 and (frame_count % frame_skip == 0):
                print(f"faces detected: {len(detected_faces)}")
                for face_info in detected_faces:
                    facial_area = face_info['facial_area'] # type: ignore
                    x, y, w, h = facial_area.get('x', 0), facial_area.get('y', 0), facial_area.get('w', 0), facial_area.get('h', 0) # type: ignore
                    cv2.rectangle(color_image, (x, y), (x + w, y + h), (0, 0, 255), 2)

                    face_crop = color_image[y: y + h, x: x + w]

                    if face_crop.size == 0:
                        continue
                    cluster = process_face(face_crop, frame_count)
                    if cluster is None or cluster.get("embeddings") is None or len(cluster["embeddings"]) == 0:
                        continue

                    current_embed = cluster["embeddings"][-1]
                    with face_state_lock:
                        latest_face_embedding = current_embed

                    matching_name = recognize_face(current_embed)

                    if matching_name:
                        with face_state_lock:
                            if matching_name not in people_greeted_this_session:
                                pending_greeting = matching_name 
                                people_greeted_this_session.add(matching_name)
                                name_queue.put(matching_name)
                

                cv2.imwrite(f"output_frames/faces_frame_{frame_count}.jpg", color_image) 


            if frame_count % frame_skip == 0:
                image_dir = f"output_frames/objects/frame_{frame_count}.jpg"
                file_path = Path(image_dir)
                cv2.imwrite(image_dir, color_image)
                live_embedding, detected_label = name_and_embed_saved_image(image_dir)

            if hunting_mode and target_object:
                best_label, best_score = find_best_match_in_database(live_embedding, spoken_label=target_object)

                if best_score >= 0.85: # type: ignore
                    hunting_mode = False
                    speak(f"I found the {target_object}")
                    target_object = ""


            results = model(color_image, stream=False)

            nearest_object = None

            for r in results:
                boxes = r.boxes.xyxy.cpu().numpy()
                classes = r.boxes.cls.cpu().numpy()
                confidences = r.boxes.conf.cpu().numpy()

                for i in range(len(boxes)):
                    x1, y1, x2, y2 = boxes[i]
                    conf = confidences[i]
                    cls = classes[i]

                    if conf > 0.5:
                        class_name = model.names[cls]
                        cv2.rectangle(color_image, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 2)

                        center_x, center_y = find_angle_from_bbox(x1, y1, x2, y2)

                        angle_x, angle_y = find_angle_from_pixel_center(center_x, center_y)

                        distance = depth_frame.get_distance(center_x, center_y) * 100

                        if distance <= 0:
                            continue

                        if nearest_object is None or distance < nearest_object["distance"]:
                            nearest_object = {"angle": angle_x, "distance": distance}

                        object_crop = color_image[int(x1) : int(x2), int(y1) : int(y2)]

                        cv2.putText(color_image, f"{class_name} {conf:.2f} {angle_x:.3f} deg {distance:.2f} cm", (int(x1), int(y1 - 10)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2) 
                        center_x = (x1 + x2) // 2
                        center_y = (y1 + y2) // 2
            
            cv2.imshow("Object Detection", color_image)

            # dealing with the two moving states of the robot for object hunting given the object detection loop 

            if nearest_object is not None:
                action = None
                with face_state_lock:
                    if approaching_phase_type == "turning":
                        approaching_phase_type = "turning_lock"
                        action = ('turn', nearest_object["angle"])
                        print(f"turn {action[1]} degrees")
                    elif approaching_phase_type == "moving":
                        approaching_phase_type = "moving_lock"
                        action = ('move', nearest_object["distance"])
                        print(f"continue straight {action[1]} cm")
                if action is not None:
                    try:
                        if action[0] == 'turn':
                            send_turning_message_to_arduino(action[1])
                        elif action[0] == 'move':
                            send_distance_message_to_arduino(action[1])
                    except Exception as e:
                        print(f"Error: {e}")
                        if action[0] == 'turn':
                            approaching_phase_type = 'turning'
                        else:
                            approaching_phase_type = 'moving'
    

            x3, y3, x4, y4 = 100, 0, 300, 100
            claw_center_x = (x3 + x4) // 2
            claw_center_y = (y3 + y4) // 2
            cv2.rectangle(color_image, (x3, y3), (x4, y4), (255, 0, 0), 2)

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

        except Exception as e:
            print(f"Error in camera loop: {e}")

    pipeline.stop()
    cv2.destroyAllWindows()


# Train the model (this might take time, consider if needed)
# model.train(data="data.yaml", epochs=100, imgsz=640, batch=16, device=0)

name_queue = queue.Queue()

def greeting(name_queue):
    while True:
        name = name_queue.get()
        if name is None:
            break
        switch_animation('happy-animation.gif', 67, 500)
        future = speak(f"Hello {name}. Nice to see you again!")
        speaking_time = future.result()
        switch_animation('idle-animation.gif', 67, 500)
        print("Finished greeting")


greeting_thread_running = True
greeting_thread = threading.Thread(target=greeting, args=(name_queue,), daemon=True)
greeting_thread.start()

cam_thread_running = True
cam_thread = threading.Thread(target=camera_loop, args=(model, name_queue), daemon=True)
cam_thread.start()

def run_tk():
    global root, player
    root = tk.Tk()
    root.attributes('-fullscreen', True)
    player = GIFPlayer(root, 'idle-animation.gif', 67, 500)
    root.mainloop()

def switch_animation(gif_name, frame_delay=67, loop_delay=500):
   root.after(0, lambda: player.switch_gif(gif_name, frame_delay, loop_delay))

tk_thread_running = True
tk_thread = threading.Thread(target=run_tk, daemon=True)
tk_thread.start()

command_list = ["youtube", "primal", "hello", "good", "forward", "good", "forward", "backward", "explore", "find", "I am"]

keyword_said = False 

while True:
    try:

        if keyboard.is_pressed('q'):
            break

        print("Listening...")

        with face_state_lock:
            pending_greeting = None
            current_face_embedding = latest_face_embedding


        with sr.Microphone() as source:
            recognizer.adjust_for_ambient_noise(source, duration=0.2)
            audio = recognizer.listen(source, timeout=3, phrase_time_limit=5)

        print("Recognizing...")
        text = recognizer.recognize_google(audio).lower()

        # robot switches to thinking mode

        switch_animation('thinking-animation.gif', 67, 500)

        print(f"Heard: {text}")

        if "youtube" in text:
            print("Opening YouTube")
            webbrowser.open('https://www.youtube.com/')

        elif "primal" in text:
            print("Opening Primal")
            webbrowser.open('https://archive.org/details/primal-s-2-e-10/Primal+S1E2.mp4')

        elif "hello" in text:
            switch_animation('happy-animation.gif', 67, 500)
            future = speak("Hello how are you doing")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
           

        elif "good" in text:
            switch_animation('talking-animation.gif', 67, 500)
            future = speak("Very good. Glad to be at your service!")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)

        elif "forward" in text:
            switch_animation('talking-animation.gif', 67, 500)
            future = speak("Ok. Moving forward now.")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
            send_action_message_to_arduino("move forward")

        elif "backward" in text:
            switch_animation('talking-animation.gif', 67, 500)
            future = speak("Ok. Moving backward now")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
            send_action_message_to_arduino("move backward")
        
        elif "explore" in text:
            switch_animation('talking-animation.gif', 67, 500)
            future = speak("Ok. It is my time to explore")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
            explore_mode()

        elif "apple" in text:   #this is the mode where the robot with detect the nearest object, turn to face it, and move towards it until it is right next to it 
            switch_animation('talking-animation.gif', 67, 500)
            with face_state_lock:
                if approaching_phase_type == None:
                    approaching_phase_type = "turning"
                else:
                    approaching_phase_type = None

            if approaching_phase_type == "turning":
                future = speak("Ok. I will now turn to face the object")
            else:   
                future = speak("Ok. I will now stop turning to face the object")
            speaking_time = future.result()

            switch_animation('idle-animation.gif', 67, 500)

        elif "find" in text:
            speak("I got you")
            with state_lock:
                hunting_mode = True
                hook = "find the"
                detected_object = text.replace(hook, "")
                target_object = detected_object
            if hunting_mode:
                explore_mode()
        
        elif "i am" in text:
            name = text.split("i am", 1)[-1].strip()
            speak(f"nice to meet you {name}")

            if not name:
                speak("Sorry, I did not get that. Could you say it again?")
            else:
                with face_state_lock:
                    current_face_embedding = latest_face_embedding
                
                if current_face_embedding is None:
                    speak("Sorry, I cannot see your face right now.")
                else:
                    successful_naming = associate_name_with_face(current_face_embedding, name)

                    if successful_naming:
                        switch_animation('happy-animation.gif', 67, 500)
                        speak(f"nice to meet you {name}. I will remember you from now on!")
                        player.switch_gif('idle-animation.gif', 67, 500)
                    else:
                        speak("I could not recognize you, since your face does not match my memory. Please try doing a different pose")
        
        elif "healthy" in text:
            switch_animation('talking-animation.gif', 67, 500)
            future = speak("Yes")
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
            # in the future: custom train for the word "kelpy" to be recognized
            keyword_said = True
        
        elif keyword_said:
            print("Waiting for prompt...")
            prompt = text.strip()
            response = send_speech_to_ollama(prompt)
            switch_animation('talking-animation.gif', 67, 500)
            future = speak(response)
            speaking_time = future.result()
            switch_animation('idle-animation.gif', 67, 500)
            keyword_said = False


    except sr.WaitTimeoutError:
        print("No speech detected")

    except sr.UnknownValueError:
        print("Could not understand audio")

    except sr.RequestError as e:
        print(f"API error: {e}")

    except Exception as e:
        print(f"Unexpected error: {e}")

    time.sleep(0.3)

