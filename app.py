"""
PantryPal Web Application - Flask Backend
AI Recipe Recommender with Voice Interface
"""

# ============================================================================
# IMPORTS AND DEPENDENCIES
# ============================================================================
# Standard library imports for file operations, regex, subprocess execution, etc.
import os
import re
import subprocess
import platform
import hashlib
# Flask framework for web server and API endpoints
from flask import Flask, render_template, request, jsonify, send_from_directory
# CORS (Cross-Origin Resource Sharing) to allow frontend to make API requests
from flask_cors import CORS
# OpenAI API client for generating recipes using GPT models
from openai import OpenAI
# Environment variable management (loads .env file)
from dotenv import load_dotenv

# ============================================================================
# INITIALIZATION AND CONFIGURATION
# ============================================================================
# Load environment variables from .env file (contains API keys, etc.)
load_dotenv()

# Create Flask application instance
app = Flask(__name__)
# Enable CORS for all routes (allows frontend to make cross-origin requests)
CORS(app)

# Initialize OpenAI client with API key from environment variables
# This client is used to generate recipes and ingredient lists
openai_api_key = os.getenv("OPENAI_API_KEY")
if not openai_api_key:
    raise ValueError("OPENAI_API_KEY not found in environment variables")
client = OpenAI(api_key=openai_api_key)

# Text-to-Speech (TTS) cache directory configuration
# Stores generated audio files to avoid regenerating the same speech
TTS_CACHE_DIR = os.path.join(os.path.dirname(__file__), 'static', 'tts_cache')
os.makedirs(TTS_CACHE_DIR, exist_ok=True)


# ============================================================================
# TEXT-TO-SPEECH (TTS) FUNCTION
# ============================================================================
def speak_tts(text, voice="Samantha"):
    """
    Generate speech audio using macOS 'say' command (local development)
    or fallback to browser TTS (production)
    
    This function:
    1. Creates a unique filename based on text content (using hash)
    2. Uses macOS 'say' command to generate AIFF audio
    3. Converts AIFF to WAV format for browser compatibility
    4. Caches the result to avoid regenerating the same speech
    
    Args:
        text: The text to convert to speech
        voice: The voice to use (default: "Samantha" on macOS)
    
    Returns:
        Path to audio file (WAV format) or None if generation fails
    """
    # Only use macOS 'say' if on macOS
    if platform.system() == "Darwin":
        try:
            # Create a safe filename from text (use hash for uniqueness)
            text_hash = hashlib.md5(text.encode()).hexdigest()[:8]
            safe_text = re.sub(r'[^\w\s-]', '', text)[:30].replace(' ', '_')
            # Use WAV format for better browser compatibility
            audio_file_aiff = os.path.join(TTS_CACHE_DIR, f"{safe_text}_{text_hash}.aiff")
            audio_file_wav = os.path.join(TTS_CACHE_DIR, f"{safe_text}_{text_hash}.wav")
            
            # Skip if file already exists (caching)
            if os.path.exists(audio_file_wav):
                return audio_file_wav
            
            # Generate audio using macOS say command (AIFF first)
            result = subprocess.run([
                "say", 
                "-v", voice, 
                "-o", audio_file_aiff,
                text
            ], capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0 and os.path.exists(audio_file_aiff):
                # Convert AIFF to WAV for browser compatibility
                try:
                    # Use afconvert (built into macOS) to convert to WAV
                    convert_result = subprocess.run([
                        "afconvert",
                        "-f", "WAVE",
                        "-d", "LEI16@22050",
                        audio_file_aiff,
                        audio_file_wav
                    ], capture_output=True, text=True, timeout=5)
                    
                    if convert_result.returncode == 0 and os.path.exists(audio_file_wav):
                        # Clean up AIFF file
                        try:
                            os.remove(audio_file_aiff)
                        except:
                            pass
                        return audio_file_wav
                    else:
                        # If conversion fails, try using the AIFF file anyway
                        print(f"WAV conversion failed, using AIFF: {convert_result.stderr}")
                        return audio_file_aiff
                except Exception as conv_error:
                    print(f"Conversion error: {conv_error}")
                    # Fall back to AIFF
                    return audio_file_aiff
            else:
                print(f"say command failed: {result.stderr}")
        except subprocess.TimeoutExpired:
            print("TTS generation timed out")
        except Exception as e:
            print(f"Error generating TTS with macOS say: {e}")
            import traceback
            traceback.print_exc()
    
    # Fallback: return None (browser will use Web Speech API)
    return None


# ============================================================================
# RECIPE PARSING HELPER FUNCTIONS
# ============================================================================
def parse_steps(text):
    """
    Parse recipe text into individual numbered steps
    
    Looks for lines that start with a number followed by punctuation
    (e.g., "1.", "2)", "3:") to identify recipe steps.
    
    Args:
        text: The full recipe text from OpenAI
    
    Returns:
        List of step strings
    """
    steps = []
    for line in text.split("\n"):
        line = line.strip()
        if line and line[0].isdigit() and any(c in line for c in ['.', ')', ':']):
            steps.append(line)
    return steps


def extract_timer(step):
    """
    Extract timer value from step text
    
    Looks for patterns like "(timer: 120 seconds)" in step text
    and extracts the numeric value.
    
    Args:
        step: A single recipe step text
    
    Returns:
        Timer value in seconds (int) or None if no timer found
    """
    m = re.search(r"timer:\s*(\d+)", step, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


def get_recipe_title(text):
    """
    Extract recipe title from recipe text
    
    The title is typically the first non-numbered line that's long enough
    to be a title (more than 5 characters).
    
    Args:
        text: The full recipe text from OpenAI
    
    Returns:
        Recipe title string or "Recipe" as fallback
    """
    lines = text.split("\n")
    for line in lines:
        line = line.strip()
        if line and not line[0].isdigit() and len(line) > 5:
            return line
    return "Recipe"


def get_ingredients_list(text):
    """
    Extract ingredients list from recipe text
    
    This function:
    1. Looks for an "Ingredients:" section in the recipe text
    2. Parses comma/semicolon-separated ingredient lists
    3. Removes "Ingredients:" prefixes from individual items
    4. Falls back to finding comma-separated lists in the first 10 lines
    5. Cleans up and limits to 10 ingredients
    
    Args:
        text: The full recipe text from OpenAI
    
    Returns:
        List of cleaned ingredient strings (max 10 items)
    """
    # Look for ingredients section
    ingredients = []
    in_ingredients = False
    
    for line in text.split("\n"):
        line_lower = line.lower()
        if "ingredient" in line_lower:
            in_ingredients = True
            continue
        if in_ingredients:
            if line.strip() and not line[0].isdigit():
                # Extract ingredient items
                # Remove "Ingredients:" prefix if present
                clean_line = re.sub(r'^ingredients:\s*', '', line, flags=re.IGNORECASE)
                items = re.split(r'[,;]', clean_line)
                ingredients.extend([item.strip() for item in items if item.strip()])
            elif line.strip() and line[0].isdigit():
                break
    
    # If no ingredients section found, try to extract from first part
    if not ingredients:
        lines = text.split("\n")
        for line in lines[:10]:
            if "," in line and not line[0].isdigit():
                # Remove "Ingredients:" prefix if present
                clean_line = re.sub(r'^ingredients:\s*', '', line, flags=re.IGNORECASE)
                items = re.split(r'[,;]', clean_line)
                ingredients.extend([item.strip() for item in items if item.strip()])
                break
    
    # Clean up: remove "Ingredients:" from any ingredient that has it
    cleaned_ingredients = []
    for ing in ingredients:
        clean_ing = re.sub(r'^ingredients:\s*', '', ing, flags=re.IGNORECASE).strip()
        if clean_ing and clean_ing.lower() != 'ingredients':
            cleaned_ingredients.append(clean_ing)
    
    return cleaned_ingredients[:10]  # Limit to 10 ingredients


# ============================================================================
# INPUT DETECTION HELPER FUNCTIONS
# ============================================================================
def has_ingredients(user_input: str) -> bool:
    """
    Check if user input contains ingredient keywords
    
    Used to determine if the user provided actual ingredients
    (e.g., "I have eggs, cheese, bread") vs. a dish name
    (e.g., "scrambled eggs").
    
    Args:
        user_input: The user's voice or text input
    
    Returns:
        True if input appears to contain ingredients, False if it's a dish name
    """
    ingredient_keywords = [
        "pasta", "rice", "bread", "cheese", "tomato", "lettuce", "cucumber",
        "carrots", "onion", "garlic", "olive oil", "eggs", "chicken", "beef",
        "vegetables", "broth", "sauce", "flour", "sugar", "butter", "milk",
        "i have", "i've got"
    ]
    text_lower = user_input.lower()
    return any(keyword in text_lower for keyword in ingredient_keywords)


def needs_both_sides(step):
    """
    Check if step mentions cooking on both sides
    
    Detects phrases like "both sides", "flip", "turn over" to determine
    if a cooking step requires a timer for each side separately.
    
    Args:
        step: A single recipe step text
    
    Returns:
        True if step requires cooking on both sides, False otherwise
    """
    step_lower = step.lower()
    both_sides_phrases = [
        "both sides", "each side", "flip", "flip over", "turn over",
        "cook on both sides", "sear both sides", "brown both sides"
    ]
    return any(phrase in step_lower for phrase in both_sides_phrases)


# ============================================================================
# FLASK ROUTES - WEB PAGES
# ============================================================================
@app.route('/')
def index():
    """
    Serve the main application page
    
    This is the entry point for the web application.
    Returns the HTML template that contains the entire frontend UI.
    """
    return render_template('index.html')


# ============================================================================
# FLASK ROUTES - API ENDPOINTS
# ============================================================================
@app.route('/api/generate-recipe', methods=['POST'])
def generate_recipe():
    """
    Generate a recipe based on ingredients and time available
    
    This is the main recipe generation endpoint. It:
    1. Receives ingredients and time available from the frontend
    2. Constructs a prompt for OpenAI GPT model
    3. Calls OpenAI API to generate a recipe
    4. Parses the recipe text into structured steps
    5. Extracts timers, both-sides flags, and ingredients
    6. Returns a JSON response with the structured recipe
    
    Request JSON:
        {
            "ingredients": "eggs, cheese, bread",
            "time_available": "30 minutes"
        }
    
    Returns:
        JSON with recipe title, steps (with timers), and ingredients list
    """
    try:
        data = request.json
        ingredients = data.get('ingredients', '')
        time_available = data.get('time_available', '30 minutes')
        
        if not ingredients:
            return jsonify({'error': 'Ingredients are required'}), 400
        
        prompt = f"""You are PantryPal, a friendly cooking assistant for college students.

User ingredients: {ingredients}

User time available: {time_available}

Provide a SHORT recipe with:

- a recipe title (first line, no numbering)

- an ingredients list (second section, format: "Ingredients: item1, item2, item3")

- numbered steps (1., 2., 3., etc.)

- indicate any step that requires a timer like: (timer: 120 seconds)

- VERY simple instructions

Format example:
Pasta with Tomato Sauce

Ingredients: pasta, tomato sauce, garlic, olive oil, salt

1. Boil water in a pot
2. Add pasta and cook for 8 minutes (timer: 480 seconds)
3. Heat tomato sauce in a pan
4. Mix pasta with sauce and serve
"""
        
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7
        )
        
        recipe_text = response.choices[0].message.content
        steps = parse_steps(recipe_text)
        
        # Process steps to extract timer info and both sides info
        processed_steps = []
        for step in steps:
            timer_value = extract_timer(step)
            both_sides = needs_both_sides(step)
            step_text = re.sub(r'\(timer:\s*\d+\s*seconds?\)', '', step, flags=re.IGNORECASE).strip()
            processed_steps.append({
                'text': step_text,
                'timer': timer_value,
                'both_sides': both_sides,
                'original': step  # Keep original for reference
            })
        
        recipe_title = get_recipe_title(recipe_text)
        ingredients_list = get_ingredients_list(recipe_text)
        
        return jsonify({
            'success': True,
            'recipe': {
                'title': recipe_title,
                'text': recipe_text,
                'steps': processed_steps,
                'ingredients': ingredients_list
            }
        })
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/get-ingredients-list', methods=['POST'])
def get_ingredients_list_endpoint():
    """
    Get list of ingredients needed for a dish name
    
    When the user provides a dish name (e.g., "scrambled eggs") instead of
    ingredients, this endpoint uses OpenAI to determine what ingredients
    are needed for that dish.
    
    Request JSON:
        {
            "dish_name": "scrambled eggs"
        }
    
    Returns:
        JSON with a comma-separated list of ingredients
    """
    try:
        data = request.json
        dish_name = data.get('dish_name', '')
        
        if not dish_name:
            return jsonify({'error': 'Dish name is required'}), 400
        
        prompt = f"""You are PantryPal, a friendly cooking assistant for college students.

The user wants to make: {dish_name}

Provide ONLY a simple comma-separated list of ingredients needed for this dish.
Do not include instructions, just the ingredients.
Keep it short and simple.

Example format: pasta, tomato sauce, garlic, olive oil, basil
"""
        
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7
        )
        
        ingredients_list = response.choices[0].message.content.strip()
        return jsonify({
            'success': True,
            'ingredients': ingredients_list
        })
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/check-input-type', methods=['POST'])
def check_input_type():
    """
    Check if user input is a dish name or ingredients
    
    Uses keyword detection to determine if the user provided:
    - A dish name (e.g., "scrambled eggs") -> needs ingredient lookup
    - Actual ingredients (e.g., "I have eggs, cheese") -> ready for recipe
    
    Request JSON:
        {
            "input": "scrambled eggs" or "I have eggs, cheese"
        }
    
    Returns:
        JSON with boolean "is_dish_name" flag
    """
    try:
        data = request.json
        user_input = data.get('input', '')
        
        if not user_input:
            return jsonify({'error': 'Input is required'}), 400
        
        is_dish_name = not has_ingredients(user_input)
        
        return jsonify({
            'success': True,
            'is_dish_name': is_dish_name
        })
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/health', methods=['GET'])
def health():
    """
    Health check endpoint
    
    Simple endpoint to verify the server is running.
    Useful for monitoring and deployment checks.
    
    Returns:
        JSON with status: 'ok'
    """
    return jsonify({'status': 'ok'})


# ============================================================================
# FLASK ROUTES - STATIC FILE SERVING
# ============================================================================
@app.route('/sounds/<filename>')
def serve_sound(filename):
    """
    Serve sound files from the sounds/ directory
    
    Serves audio files like startup.wav, timer_done.wav, recipe_done.wav
    to the frontend for playback during the cooking experience.
    
    Args:
        filename: Name of the sound file (e.g., "startup.wav")
    
    Returns:
        Audio file or 404 error if file not found
    """
    sounds_dir = os.path.join(os.path.dirname(__file__), 'sounds')
    try:
        # Verify the file exists
        file_path = os.path.join(sounds_dir, filename)
        if not os.path.exists(file_path):
            print(f"Sound file not found: {file_path}")
            print(f"Looking in directory: {sounds_dir}")
            print(f"Files in sounds dir: {os.listdir(sounds_dir) if os.path.exists(sounds_dir) else 'Directory not found'}")
            return jsonify({'error': f'Sound file not found: {filename}'}), 404
        return send_from_directory(sounds_dir, filename)
    except Exception as e:
        print(f"Error serving sound {filename}: {e}")
        print(f"Looking in: {sounds_dir}")
        return jsonify({'error': f'Error serving sound: {str(e)}'}), 500


@app.route('/api/text-to-speech', methods=['POST'])
def text_to_speech():
    """
    Generate text-to-speech audio using macOS say command (local) or return fallback
    
    This endpoint:
    1. Receives text to convert to speech
    2. Calls speak_tts() to generate audio file (or use cache)
    3. Serves the audio file to the frontend
    4. Falls back to browser TTS if server-side generation fails
    
    Note: Currently, the frontend uses browser TTS directly, but this endpoint
    is available for server-side TTS if needed.
    
    Request JSON:
        {
            "text": "Hello! I am PantryPal...",
            "voice": "Samantha" (optional)
        }
    
    Returns:
        Audio file (WAV) or JSON fallback message
    """
    try:
        data = request.json
        text = data.get('text', '')
        voice = data.get('voice', 'Samantha')
        
        if not text:
            return jsonify({'error': 'No text provided'}), 400
        
        # Try to generate audio file
        audio_file = speak_tts(text, voice)
        
        if audio_file and os.path.exists(audio_file):
            # Determine MIME type based on file extension
            filename = os.path.basename(audio_file)
            if filename.endswith('.wav'):
                mimetype = 'audio/wav'
            elif filename.endswith('.aiff'):
                mimetype = 'audio/x-aiff'
            else:
                mimetype = 'audio/wav'
            
            return send_from_directory(
                TTS_CACHE_DIR, 
                filename,
                mimetype=mimetype
            )
        else:
            # Fallback: return indication to use browser TTS
            return jsonify({
                'fallback': True,
                'message': 'TTS not available on server, use browser TTS'
            }), 200
    
    except Exception as e:
        print(f"Error in text-to-speech: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@app.route('/tts_cache/<filename>')
def serve_tts_cache(filename):
    """
    Serve cached TTS audio files
    
    Serves pre-generated text-to-speech audio files from the cache directory.
    These files are created by speak_tts() and reused to avoid regeneration.
    
    Args:
        filename: Name of the cached audio file
    
    Returns:
        Audio file or 404 error if file not found
    """
    try:
        return send_from_directory(TTS_CACHE_DIR, filename)
    except Exception as e:
        return jsonify({'error': f'File not found: {filename}'}), 404


# ============================================================================
# APPLICATION ENTRY POINT
# ============================================================================
if __name__ == '__main__':
    """
    Main entry point when running the Flask app directly (not via WSGI server)
    
    This:
    1. Gets the port from environment variable (default: 5001)
    2. Starts the Flask development server
    3. Listens on all interfaces (0.0.0.0) to allow network access
    
    For production, use a WSGI server like gunicorn instead:
        gunicorn -w 4 -b 0.0.0.0:5001 app:app
    """
    port = int(os.environ.get('PORT', 5001))
    print(f"Starting PantryPal server on port {port}")
    print(f"Open http://localhost:{port} in your browser")
    app.run(host='0.0.0.0', port=port, debug=False)

