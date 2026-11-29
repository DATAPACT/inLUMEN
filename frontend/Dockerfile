FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a

# Set working directory
WORKDIR /app

# Copy package files and install dependencies
COPY package*.json ./
RUN npm ci

# Copy the rest of the frontend
COPY . .

# Expose the same port your Vite app uses
EXPOSE 8080

# Run the development server, binding to all interfaces
CMD ["npm", "run", "dev", "--", "--host"]
